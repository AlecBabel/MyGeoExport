# SPDX-License-Identifier: GPL-3.0-or-later

"""Write a portable OGC KML document and its local icons to one KMZ."""
import base64
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile, SpooledTemporaryFile
from xml.etree.ElementTree import Element, SubElement, tostring
from zipfile import ZIP64_LIMIT, ZIP_DEFLATED, ZipFile

from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, Qt
from qgis.PyQt.QtGui import QImage, QPainter
from qgis.PyQt.QtSvg import QSvgRenderer

from .format_ms import NoDrawableFeatures, xml_text


KML_FIELD_NAMES = {"name", "description", "timestamp", "begin", "end", "altitudemode",
                   "tessellate", "extrude", "visibility", "draworder", "icon", "snippet", "id"}


def element(parent, tag, value):
    SubElement(parent, tag).text = xml_text(value)


def kml_color(css):
    rgb = css.removeprefix("#")
    if len(rgb) == 6:
        rgb += "ff"
    return "".join(rgb[i:i+2] for i in (6, 4, 2, 0))


def inline_data(value):
    match = re.fullmatch(r'eval\(data\("([A-Za-z0-9+/=]+)"\)\)', value)
    return base64.b64decode(match[1], validate=True) if match else b""


def svg_image(data, side):
    document = QSvgRenderer(QByteArray(data))
    if not document.isValid():
        return None
    image = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        document.render(painter)
    finally:
        painter.end()
    return image


def png_data(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data
    image = svg_image(data, 24)
    if image is None:
        return b""
    payload = QByteArray()
    sink = QBuffer(payload)
    if not sink.open(QIODevice.OpenModeFlag.WriteOnly):
        return b""
    try:
        return bytes(payload) if image.save(sink, "PNG") else b""
    finally:
        sink.close()


def solid_fill(style):
    if "fill-color" in style:
        return style["fill-color"]
    tile = svg_image(inline_data(style.get("fill-image", "")), 8)
    if tile is None:
        return "#00000000"
    samples = [tile.pixelColor(x, y) for y in range(8) for x in range(8)]
    alpha = sum(c.alpha() for c in samples)
    if alpha == 0:
        return "#00000000"
    channels = [round(sum(c.alpha() * get(c) for c in samples) / alpha)
                for get in (lambda c: c.red(), lambda c: c.green(), lambda c: c.blue())]
    return "#" + "".join(f"{v:02x}" for v in (*channels, round(alpha / len(samples))))


def is_pattern(style):
    data = inline_data(style.get("fill-image", ""))
    if b"<rect " not in data:  # flat alpha tiles use a single SVG path
        return False
    tile = svg_image(data, 8)
    return tile is not None and any(tile.pixel(x, y) != tile.pixel(0, 0)
                                    for y in range(8) for x in range(8))


def style_node(key, selector, css, archive, images):
    style = Element("Style", {"id": key})
    if selector == "node":
        icon = SubElement(style, "IconStyle")
        asset = png_data(inline_data(css.get("icon-image", "")))
        element(icon, "scale", css.get("icon-scale", "1") if asset else "0")
        if asset:
            path = "icons/" + sha256(asset).hexdigest() + ".png"
            if path not in images:
                archive.writestr(path, asset)
                images.add(path)
            element(SubElement(icon, "Icon"), "href", path)
            SubElement(icon, "hotSpot", x="0.5", y="0.5", xunits="fraction", yunits="fraction")
    label = SubElement(style, "LabelStyle")
    if "text" in css:
        element(label, "color", kml_color(css.get("text-color", "#ffffff")))
        element(label, "scale", f'{float(css.get("font-size", "11")) / 11:.3f}')
    else:
        element(label, "scale", "0")
    if selector != "node":
        stroke = SubElement(style, "LineStyle")
        element(stroke, "color", kml_color(css.get("dashes-color", css.get("color", "#00000000"))))
        width = css.get("dashes-width", css.get("width", "0 pt")).removesuffix(" pt")
        element(stroke, "width", f"{float(width) * 4 / 3:.3f}")
    if selector == "area":
        poly = SubElement(style, "PolyStyle")
        ink = kml_color(solid_fill(css))
        element(poly, "color", ink)
        element(poly, "fill", "0" if ink.startswith("00") else "1")
        strokes = kml_color(css.get("dashes-color", css.get("color", "#00000000")))
        element(poly, "outline", "0" if strokes.startswith("00") else "1")
    return style


def coordinate_text(coords):
    return " ".join(",".join(f"{float(number):.8f}".rstrip("0").rstrip(".")
                             for number in c[:3]) for c in coords)


def geometry(parent, kind, coords):
    if kind.startswith("Multi"):
        multi = SubElement(parent, "MultiGeometry")
        for part in coords:
            geometry(multi, kind[5:], part)
    elif kind == "Polygon":
        poly = SubElement(parent, kind)
        for i, ring in enumerate(coords):
            boundary = SubElement(poly, "outerBoundaryIs" if i == 0 else "innerBoundaryIs")
            element(SubElement(boundary, "LinearRing"), "coordinates", coordinate_text(ring))
    elif kind in ("Point", "LineString"):
        element(SubElement(parent, kind), "coordinates",
                coordinate_text([coords] if kind == "Point" else coords))
    else:
        raise ValueError("Unsupported KML geometry.")


def placemark(feature, styles):
    node = Element("Placemark")
    attrs = feature["properties"]
    p = styles.prefix
    if p + "name" in attrs:
        element(node, "name", attrs[p + "name"])
        # KML clients may treat descriptions as HTML. Escape literal feature data.
        element(node, "description", "<br/>".join(escape(line) for line in attrs[p + "description"].splitlines()))
    elif attrs.get(p + "label"):
        element(node, "name", attrs[p + "label"])
    element(node, "styleUrl", "#" + attrs[styles.key])
    if p + "layer" in attrs:
        extended = SubElement(node, "ExtendedData")
        blocked = KML_FIELD_NAMES | {k.casefold() for k in attrs}
        for key, value in attrs.items():
            if key.startswith(p) and key != p + "layer":
                continue
            out = key
            if key.casefold() in KML_FIELD_NAMES:
                # A provider which reads KML as a table must not let an
                # ExtendedData field named "name" override Placemark/name.
                out = "attribute_" + out
                while out.casefold() in blocked:
                    out = "attribute_" + out
                blocked.add(out.casefold())
            data = SubElement(extended, "Data", {"name": xml_text(out)})
            if key == p + "layer":
                element(data, "displayName", "Layer")
            elif out != key:
                element(data, "displayName", key)
            if value is not None:
                element(data, "value", value if isinstance(value, str)
                        else json.dumps(value, ensure_ascii=False))
    shape = feature["geometry"]
    geometry(node, shape["type"], shape["coordinates"])
    return node


def write_kmz(path, name, features, styles):
    path = Path(path)
    temporary = None
    try:
        with SpooledTemporaryFile(max_size=4 * 1024 * 1024) as spool:
            count = 0
            for feature in features:
                spool.write(tostring(placemark(feature, styles), encoding="utf-8") + b"\n")
                count += 1
            if not count:
                raise NoDrawableFeatures("No drawable features in the selected layers.")
            with NamedTemporaryFile(dir=path.parent, prefix=".mygeoexport-", delete=False) as tmp:
                temporary = Path(tmp.name)
            with ZipFile(temporary, "w", ZIP_DEFLATED) as archive:
                images = set()
                definitions = [tostring(style_node(key, kind, css, archive, images), encoding="utf-8")
                               for key, kind, css in styles.definitions()]
                large = spool.tell() + sum(map(len, definitions)) + 4096 >= ZIP64_LIMIT
                with archive.open("doc.kml", "w", force_zip64=large) as document:
                    document.write(b'<?xml version="1.0" encoding="UTF-8"?>\n'
                                   b'<kml xmlns="http://www.opengis.net/kml/2.2"><Document>\n')
                    title = Element("name")
                    title.text = xml_text(name)
                    document.write(tostring(title, encoding="utf-8") + b"\n")
                    for definition in definitions:
                        document.write(definition + b"\n")
                    spool.seek(0)
                    shutil.copyfileobj(spool, document)
                    document.write(b"</Document></kml>\n")
        os.replace(temporary, path)
        return count
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
