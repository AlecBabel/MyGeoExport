# SPDX-License-Identifier: GPL-3.0-or-later

"""Write a portable OGC KML document and its local icons to one KMZ."""
import base64
from contextlib import contextmanager
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile, SpooledTemporaryFile
from zipfile import ZIP64_LIMIT, ZIP_DEFLATED, ZipFile

from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, Qt, QXmlStreamWriter
from qgis.PyQt.QtGui import QImage, QPainter
from qgis.PyQt.QtSvg import QSvgRenderer

from .format_ms import NoDrawableFeatures, xml_text


KML_FIELD_NAMES = {"name", "description", "timestamp", "begin", "end", "altitudemode",
                   "tessellate", "extrude", "visibility", "draworder", "icon", "snippet", "id"}


@contextmanager
def tag(writer, tag_name, **attributes):
    writer.writeStartElement(tag_name)
    for key, value in attributes.items():
        writer.writeAttribute(key, xml_text(value))
    yield
    writer.writeEndElement()


def element(writer, name, value):
    writer.writeTextElement(name, xml_text(value))


def fragment(write, *args):
    """Generate one KML fragment without reading an XML document."""
    payload = QByteArray()
    writer = QXmlStreamWriter(payload)
    write(writer, *args)
    if writer.hasError():
        raise OSError("Could not serialize KML.")
    return bytes(payload)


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


def style_node(writer, key, selector, css, archive, images):
    with tag(writer, "Style", id=key):
        if selector == "node":
            with tag(writer, "IconStyle"):
                asset = png_data(inline_data(css.get("icon-image", "")))
                element(writer, "scale", css.get("icon-scale", "1") if asset else "0")
                if asset:
                    path = "icons/" + sha256(asset).hexdigest() + ".png"
                    if path not in images:
                        archive.writestr(path, asset)
                        images.add(path)
                    with tag(writer, "Icon"):
                        element(writer, "href", path)
                    writer.writeEmptyElement("hotSpot")
                    for field, value in (("x", "0.5"), ("y", "0.5"), ("xunits", "fraction"), ("yunits", "fraction")):
                        writer.writeAttribute(field, value)
        with tag(writer, "LabelStyle"):
            if "text" in css:
                element(writer, "color", kml_color(css.get("text-color", "#ffffff")))
                element(writer, "scale", f'{float(css.get("font-size", "11")) / 11:.3f}')
            else:
                element(writer, "scale", "0")
        if selector != "node":
            with tag(writer, "LineStyle"):
                element(writer, "color", kml_color(css.get("dashes-color", css.get("color", "#00000000"))))
                width = css.get("dashes-width", css.get("width", "0 pt")).removesuffix(" pt")
                element(writer, "width", f"{float(width) * 4 / 3:.3f}")
        if selector == "area":
            with tag(writer, "PolyStyle"):
                ink = kml_color(solid_fill(css))
                element(writer, "color", ink)
                element(writer, "fill", "0" if ink.startswith("00") else "1")
                strokes = kml_color(css.get("dashes-color", css.get("color", "#00000000")))
                element(writer, "outline", "0" if strokes.startswith("00") else "1")


def coordinate_text(coords):
    return " ".join(",".join(f"{float(number):.8f}".rstrip("0").rstrip(".")
                             for number in c[:3]) for c in coords)


def geometry(writer, kind, coords):
    if kind.startswith("Multi"):
        with tag(writer, "MultiGeometry"):
            for part in coords:
                geometry(writer, kind[5:], part)
    elif kind == "Polygon":
        with tag(writer, "Polygon"):
            for i, ring in enumerate(coords):
                with tag(writer, "outerBoundaryIs" if i == 0 else "innerBoundaryIs"):
                    with tag(writer, "LinearRing"):
                        element(writer, "coordinates", coordinate_text(ring))
    elif kind in ("Point", "LineString"):
        with tag(writer, kind):
            element(writer, "coordinates", coordinate_text([coords] if kind == "Point" else coords))
    else:
        raise ValueError("Unsupported KML geometry.")


def extended_data(writer, attrs, prefix):
    blocked = KML_FIELD_NAMES | {key.casefold() for key in attrs}
    with tag(writer, "ExtendedData"):
        for key, value in attrs.items():
            if key.startswith(prefix) and key != prefix + "layer":
                continue
            out = key
            if key.casefold() in KML_FIELD_NAMES:
                # Avoid overriding Placemark/name in readers which treat KML as a table.
                out = "attribute_" + out
                while out.casefold() in blocked:
                    out = "attribute_" + out
                blocked.add(out.casefold())
            with tag(writer, "Data", name=out):
                if key == prefix + "layer":
                    element(writer, "displayName", "Layer")
                elif out != key:
                    element(writer, "displayName", key)
                if value is not None:
                    element(writer, "value", value if isinstance(value, str)
                            else json.dumps(value, ensure_ascii=False))


def placemark(writer, feature, styles):
    attrs = feature["properties"]
    p = styles.prefix
    with tag(writer, "Placemark"):
        if p + "name" in attrs:
            element(writer, "name", attrs[p + "name"])
            # KML clients may treat descriptions as HTML. Escape literal feature data.
            description = "<br/>".join(escape(line) for line in attrs[p + "description"].splitlines())
            element(writer, "description", description)
        elif attrs.get(p + "label"):
            element(writer, "name", attrs[p + "label"])
        element(writer, "styleUrl", "#" + attrs[styles.key])
        if p + "layer" in attrs:
            extended_data(writer, attrs, p)
        shape = feature["geometry"]
        geometry(writer, shape["type"], shape["coordinates"])


def write_kmz(path, name, features, styles):
    path = Path(path)
    temporary = None
    try:
        with SpooledTemporaryFile(max_size=4 * 1024 * 1024) as spool:
            count = 0
            for feature in features:
                spool.write(fragment(placemark, feature, styles) + b"\n")
                count += 1
            if not count:
                raise NoDrawableFeatures("No drawable features in the selected layers.")
            with NamedTemporaryFile(dir=path.parent, prefix=".mygeoexport-", delete=False) as tmp:
                temporary = Path(tmp.name)
            with ZipFile(temporary, "w", ZIP_DEFLATED) as archive:
                images = set()
                definitions = [fragment(style_node, key, kind, css, archive, images)
                               for key, kind, css in styles.definitions()]
                large = spool.tell() + sum(map(len, definitions)) + 4096 >= ZIP64_LIMIT
                with archive.open("doc.kml", "w", force_zip64=large) as document:
                    document.write(b'<?xml version="1.0" encoding="UTF-8"?>\n'
                                   b'<kml xmlns="http://www.opengis.net/kml/2.2"><Document>\n')
                    document.write(fragment(element, "name", name) + b"\n")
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
