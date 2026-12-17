# SPDX-License-Identifier: GPL-3.0-or-later

"""Convert QGIS renderer output into portable vector styles."""
import base64
import json
import math
from pathlib import Path
import re
from html.parser import HTMLParser

from qgis.PyQt.QtCore import QByteArray, QDate, QDateTime, QSize, QTime, Qt
from qgis.PyQt.QtGui import QBrush, QColor, QFont, QFontMetricsF, QImage, QPainter
from qgis.core import (
    Qgis, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsExpression,
    QgsExpressionContext, QgsExpressionContextScope, QgsExpressionContextUtils, QgsFeatureRequest, QgsGeometry,
    QgsCentroidFillSymbolLayer, QgsFontMarkerSymbolLayer, QgsLabelLineSettings, QgsLinePatternFillSymbolLayer,
    QgsMarkerLineSymbolLayer, QgsPalLayerSettings, QgsPointPatternFillSymbolLayer, QgsPointXY, QgsProject, QgsProperty,
    QgsPropertyCollection, QgsRenderContext, QgsRuleBasedLabeling,
    QgsSimpleFillSymbolLayer, QgsSimpleLineSymbolLayer, QgsSimpleMarkerSymbolLayer, QgsSvgMarkerSymbolLayer,
    QgsSymbol, QgsSymbolLayer, QgsSymbolLayerUtils, QgsVariantUtils,
)

from .format_ms import Styles, write_ms
from .format_kmz import is_pattern, write_kmz


class Cancelled(Exception):
    pass


class MissingCRS(ValueError):
    def __init__(self, layer_name):
        self.layer_name = layer_name
        super().__init__(f'Layer "{layer_name}" has no valid CRS.')


SELECTOR = {"Point": "node", "MultiPoint": "node", "LineString": "line",
            "MultiLineString": "line", "Polygon": "area", "MultiPolygon": "area"}
RENDERERS = {"singleSymbol", "categorizedSymbol", "graduatedSymbol", "RuleRenderer"}
DASH = {
    Qt.PenStyle.DashLine: (4, 2),
    Qt.PenStyle.DotLine: (1, 2),
    Qt.PenStyle.DashDotLine: (4, 2, 1, 2),
    Qt.PenStyle.DashDotDotLine: (4, 2, 1, 2, 1, 2),
}


BRIGHTEN = .2


def lighten(value):
    r, g, b, a = value.getRgb()
    return QColor(*(round(c + (255 - c) * BRIGHTEN) for c in (r, g, b)), a)


def boost_alpha(alpha, boost):
    return min(255, round(alpha + (255 - alpha) * boost)) if alpha > 0 else 0


def color(value, opacity=1.0, brighten=True, boost=0.):
    if brighten:
        value = lighten(value)
    r, g, b, a = value.getRgb()
    alpha = boost_alpha(max(0, a * opacity), boost)
    return f"#{r:02x}{g:02x}{b:02x}" + (f"{alpha:02x}" if alpha < 255 else "")


def polygon_fill(value, opacity, boost=0.):
    ink = color(value, opacity, boost=boost)
    if len(ink) == 7:
        return {"fill-color": ink}
    # Guru's vector overlay can render a hex-alpha fill as opaque. Use its
    # inline fill-image path instead, with alpha encoded in the SVG tile.
    # A single flat tile preserves the polygon geometry, holes and outline.
    alpha = int(ink[7:], 16) / 255
    tile = (f'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8">'
            f'<path d="M0 0H8V8H0Z" fill="{ink[:7]}" opacity="{alpha:.6f}"/>'
            '</svg>')
    return svg_fill(tile)


def svg_fill(svg):
    encoded = base64.b64encode(svg.encode("ascii")).decode("ascii")
    return {"fill-image": f'eval(data("{encoded}"))'}


QT_HATCHES = {
    Qt.BrushStyle.HorPattern, Qt.BrushStyle.VerPattern, Qt.BrushStyle.CrossPattern,
    Qt.BrushStyle.BDiagPattern, Qt.BrushStyle.FDiagPattern, Qt.BrushStyle.DiagCrossPattern,
    Qt.BrushStyle.Dense1Pattern, Qt.BrushStyle.Dense2Pattern, Qt.BrushStyle.Dense3Pattern,
    Qt.BrushStyle.Dense4Pattern, Qt.BrushStyle.Dense5Pattern, Qt.BrushStyle.Dense6Pattern,
    Qt.BrushStyle.Dense7Pattern,
}


PATTERN_FILLS = (QgsLinePatternFillSymbolLayer, QgsPointPatternFillSymbolLayer)


def qgis_pattern_tile(part, opacity, note, boost):
    # Use the same repeat tile as native QGIS SLD export for line/point fills.
    tile = part.toTiledPatternImage()
    if tile.isNull() or min(tile.width(), tile.height()) < 1:
        note("A polygon pattern could not be rendered and was omitted.")
        return None
    if tile.width() > 128 or tile.height() > 128:
        tile = tile.scaled(128, 128, Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        note("A large polygon pattern tile was reduced for export.")
    tile = tile.convertToFormat(QImage.Format.Format_ARGB32)
    for y in range(tile.height()):
        for x in range(tile.width()):
            ink = lighten(tile.pixelColor(x, y))
            ink.setAlpha(boost_alpha(ink.alpha() * opacity, boost))
            tile.setPixelColor(x, y, ink)
    return tile


def fill_stack(fills, opacity, note, boost=0.):
    active = [part for part in fills
              if not isinstance(part, QgsSimpleFillSymbolLayer)
              or part.brushStyle() != Qt.BrushStyle.NoBrush]
    if not active:
        return polygon_fill(QColor(0, 0, 0, 0), 0)
    if (len(active) == 1 and isinstance(active[0], QgsSimpleFillSymbolLayer)
            and active[0].brushStyle() == Qt.BrushStyle.SolidPattern):
        return polygon_fill(active[0].color(), opacity, boost)
    width = height = 1
    brushes = []
    for part in active:
        if isinstance(part, PATTERN_FILLS):
            pattern = qgis_pattern_tile(part, opacity, note, boost)
            if pattern is None:
                continue
            w, h = pattern.width(), pattern.height()
            brush = QBrush(pattern)
        else:
            style = part.brushStyle()
            if style != Qt.BrushStyle.SolidPattern and style not in QT_HATCHES:
                note("An unsupported polygon brush was omitted instead of flattened.")
                continue
            ink = lighten(part.color())
            ink.setAlpha(boost_alpha(ink.alpha() * opacity, boost))
            brush = QBrush(ink, style)
            w = h = 1 if style == Qt.BrushStyle.SolidPattern else 8
        next_w, next_h = math.lcm(width, w), math.lcm(height, h)
        if max(next_w, next_h) > 128:
            note("A polygon pattern layer was omitted because its repeat does not fit the combined tile.")
            continue
        width, height = next_w, next_h
        brushes.append(brush)
    if not brushes:
        return polygon_fill(QColor(0, 0, 0, 0), 0)
    tile = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    tile.fill(Qt.GlobalColor.transparent)
    painter = QPainter(tile)
    try:
        for brush in brushes:
            painter.fillRect(0, 0, width, height, brush)
    finally:
        painter.end()
    rows = []
    for y in range(height):
        x = 0
        while x < width:
            value = tile.pixel(x, y)
            end = x + 1
            while end < width and tile.pixel(end, y) == value:
                end += 1
            ink = tile.pixelColor(x, y)
            if ink.alpha():
                rows.append(f'<rect x="{x}" y="{y}" width="{end-x}" height="1" '
                            f'fill="{ink.name()}" opacity="{ink.alphaF():.6f}"/>')
            x = end
    return svg_fill(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
                    + "".join(rows) + '</svg>')


def num(value, floor=0, ceiling=5000):
    value = float(value)
    return f"{max(floor, min(ceiling, value)):.3f}".rstrip("0").rstrip(".") if math.isfinite(value) else "0"


def points(value, unit, context, note, warn=True):
    factors = {Qgis.RenderUnit.Millimeters: 72 / 25.4, Qgis.RenderUnit.Points: 1,
               Qgis.RenderUnit.Pixels: .75, Qgis.RenderUnit.Inches: 72}
    if unit in factors:
        return max(0, value * factors[unit])
    if warn:
        note("Map-unit sizes were converted at the current QGIS scale.")
    return max(0, context.convertToPainterUnits(value, unit) * 72 /
               max(1., 25.4 * context.scaleFactor()))


def stroke_dashes(out, pattern, ink, note):
    if (pattern and len(pattern) <= 8 and len(pattern) % 2 == 0
            and all(math.isfinite(v) and v >= 0 for v in pattern) and sum(pattern) > 0):
        budget = 62 / sum(pattern)
        # Older mobile importers reject decimal lengths inside dash lists.
        # Keep the relative pattern at small widths and stay below 64 points.
        scale = max(1., min(64., 1 / min(v for v in pattern if v > 0)))
        scaled = [max(1., v * min(scale, budget)) for v in pattern]
        runs = [max(1, math.floor(v + .5)) for v in scaled]
        while sum(runs) > 63:
            idx = max((i for i, value in enumerate(runs) if value > 1),
                      key=lambda i: (runs[i] - scaled[i], runs[i]))
            runs[idx] -= 1
        out.update({"dashes": ",".join(map(str, runs)),
                    "dashes-width": out["width"], "dashes-color": ink, "color": "#00000000"})
        if budget < 1:
            note("Long dash patterns were shortened to fit the MS format.")
    elif pattern:
        note("An unsupported dash pattern was exported as a solid stroke.")
    return out


def line_style(part, context, opacity, note, symbol_scale=1., boost=0.):
    if part.penStyle() == Qt.PenStyle.NoPen:
        return {"color": "#00000000", "width": "0 pt"}
    width = max(.1, points(part.width(), part.widthUnit(), context, note) * symbol_scale)
    ink = color(part.color(), opacity, boost=boost)
    out = {"color": ink, "width": num(width) + " pt",
           "linecap": {Qt.PenCapStyle.FlatCap: "none", Qt.PenCapStyle.SquareCap: "square"}.get(part.penCapStyle(), "round"),
           "linejoin": "bevel" if part.penJoinStyle() == Qt.PenJoinStyle.BevelJoin else "round"}
    if part.useCustomDashPattern():
        unit = part.customDashPatternUnit()
        pattern = [points(x, unit, context, note) * symbol_scale for x in part.customDashVector()]
    else:
        pattern = [x * width for x in DASH.get(part.penStyle(), ())]
    if pattern and hasattr(part, "dashPatternOffset") and part.dashPatternOffset():
        note("Custom dash phase offsets are not transferred.")
    return stroke_dashes(out, pattern, ink, note)


def marker_svg(image):
    # The inline binary form is documented with SVG. Convert painted symbol
    # pixels to a small SVG with no external font/image references.
    if max(image.width(), image.height()) > 96:
        image = image.scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    paths = {}
    for y in range(image.height()):
        x = 0
        while x < image.width():
            ink = image.pixelColor(x, y)
            rgba = ink.getRgb()
            end = x + 1
            while end < image.width() and image.pixelColor(end, y).getRgb() == rgba:
                end += 1
            if rgba[3]:
                paths.setdefault(rgba, []).append(f"M{x} {y}h{end-x}v1H{x}Z")
            x = end
    w, h = image.width(), image.height()
    body = "".join(f'<path d="{"".join(path)}" fill="#{r:02x}{g:02x}{b:02x}" opacity="{a/255:.6f}"/>'
                   for (r, g, b, a), path in paths.items())
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
            f'viewBox="0 0 {w} {h}">{body}</svg>').encode("ascii")


def marker_style(symbol, context, layer_opacity, note, symbol_scale=1., boost=0.):
    # Render Qt's own symbol preview and embed the painted result without
    # local paths, external images or fonts from the original QGIS style.
    copy = symbol.clone()
    copy.setOpacity(copy.opacity() * layer_opacity)
    if copy.opacity() <= 0:
        return {"icon-scale": "0"}
    width = points(copy.size(), copy.sizeUnit(), context, note)
    side = min(256, max(18, math.ceil(width * 96 / 72) + 8))
    pixmap = QgsSymbolLayerUtils.symbolPreviewPixmap(copy, QSize(side, side), 0)
    if not pixmap.isNull():
        painter = QPainter(pixmap)
        try:
            # SourceAtop lightens pixels that exist without filling their
            # transparent background or increasing their alpha.
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            painter.fillRect(pixmap.rect(), QColor(255, 255, 255, round(255 * BRIGHTEN)))
        finally:
            painter.end()
    data = None
    if not pixmap.isNull():
        # Avoid shipping a transparent image for previews that QGIS can't render.
        image = pixmap.toImage()
        if any(image.pixelColor(x, y).alpha() for y in range(image.height()) for x in range(image.width())):
            if boost:
                image = image.convertToFormat(QImage.Format.Format_ARGB32)
                peak = max(image.pixelColor(x, y).alpha()
                           for y in range(image.height()) for x in range(image.width()))
                factor = boost_alpha(peak, boost) / peak
                for y in range(image.height()):
                    for x in range(image.width()):
                        ink = image.pixelColor(x, y)
                        if ink.alpha():
                            # Scale the antialiased edge with the painted area,
                            # leaving the surrounding transparent pixels intact.
                            ink.setAlpha(min(255, round(ink.alpha() * factor)))
                            image.setPixelColor(x, y, ink)
            data = marker_svg(image)
    if data is None:
        note("A point symbol could not be rendered; a generic marker was substituted.")
        rgba = color(symbol.color(), copy.opacity(), boost=boost)
        a = int(rgba[7:9], 16) / 255 if len(rgba) == 9 else 1
        data = (f'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16">'
                f'<circle cx="8" cy="8" r="6" fill="{rgba[:7]}" fill-opacity="{a:.4f}"/></svg>').encode()
    encoded = base64.b64encode(bytes(data)).decode("ascii")
    return {"icon-image": f'eval(data("{encoded}"))', "icon-scale": num(1.35 * symbol_scale),
            "image-allow-overlap": "true"}


def property_name(definitions, key):
    definition = definitions.get(key)
    return (definition.description() or definition.name()) if definition else str(key)


def override(properties, key, ec, original, conversion, consumed, note, definitions, *, optional_aux=False):
    key = int(getattr(key, "value", key))
    if not properties.isActive(key):
        return original
    consumed.add(key)
    ec.setOriginalValueVariable(original)
    prop = properties.property(key)
    raw, ok = prop.value(ec)
    raw = None if QgsVariantUtils.isNull(raw) else raw
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        # QGIS uses the stored style when a valid override returns NULL or
        # an empty field. Only an invalid expression/missing field is a warning.
        kind = prop.propertyType()
        invalid = kind == Qgis.PropertyType.Field and ec.fields().indexFromName(prop.field()) < 0
        if not ok and kind == Qgis.PropertyType.Expression:
            expr = QgsExpression(prop.expressionString())
            invalid = expr.hasParserError() or not expr.prepare(ec)
            if not invalid:
                expr.evaluate(ec)
                invalid = expr.hasEvalError()
        if invalid and not (optional_aux and kind == Qgis.PropertyType.Field
                            and prop.field().casefold().startswith("auxiliary_storage_labeling_")):
            note("Used the default for: " + property_name(definitions, key))
        return original
    value, ok = getattr(QgsProperty.fromValue(raw), "valueAs" + conversion)(ec, original)
    if not ok or (isinstance(value, float) and not math.isfinite(value)):
        note("Used the default for: " + property_name(definitions, key))
        return original
    return value


def report_unresolved(properties, consumed, definitions, prefix, note):
    names = sorted({property_name(definitions, key) for key in properties.propertyKeys()
                    if properties.isActive(key) and key not in consumed})
    if names:
        note(prefix + "; ".join(names))


def expression_copy(context):
    ec = QgsExpressionContext(context.expressionContext())
    ec.appendScope(QgsExpressionContextScope("MyGeoExport feature styling"))
    return ec


def has_dynamic_symbol(symbol):
    return symbol.dataDefinedProperties().hasActiveProperties() or any(
        part.dataDefinedProperties().hasActiveProperties()
        or (isinstance(part, QgsCentroidFillSymbolLayer) and part.subSymbol() is not None
            and has_dynamic_symbol(part.subSymbol()))
        for part in symbol.symbolLayers())


def resolved_symbol(symbol, context, note):
    if not has_dynamic_symbol(symbol):
        return symbol
    sym = symbol.clone()
    ec = expression_copy(context)
    props = sym.dataDefinedProperties()
    symbol_defs = QgsSymbol.propertyDefinitions()
    used = set()
    value = override(props, QgsSymbol.Property.Opacity, ec, sym.opacity() * 100, "Double", used, note, symbol_defs)
    sym.setOpacity(max(0., min(1., value / 100)))
    report_unresolved(props, used, symbol_defs, "Symbol parameters not transferred: ", note)
    for key in used:
        props.setProperty(key, QgsProperty())
    property_key = QgsSymbolLayer.Property
    definitions = QgsSymbolLayer.propertyDefinitions()
    for part in sym.symbolLayers():
        if isinstance(part, QgsCentroidFillSymbolLayer):
            base = part.subSymbol()
            if base is not None and has_dynamic_symbol(base):
                part.setSubSymbol(resolved_symbol(base, context, note))
        props = part.dataDefinedProperties()
        if not props.hasActiveProperties():
            continue
        used = set()

        def set_value(key, getter, setter, conversion, decode=None, encode=None):
            if props.isActive(int(getattr(key, "value", key))):
                original = getattr(part, getter)()
                value = override(props, key, ec, encode(original) if encode else original,
                                 conversion, used, note, definitions)
                if decode:
                    value = decode(value)
                getattr(part, setter)(value)

        set_value(property_key.LayerEnabled, "enabled", "setEnabled", "Bool")
        if part.enabled():
            if isinstance(part, QgsSimpleLineSymbolLayer):
                set_value(property_key.StrokeColor, "color", "setColor", "Color")
                set_value(property_key.StrokeWidth, "width", "setWidth", "Double", lambda n: max(0., n))
                set_value(property_key.StrokeStyle, "penStyle", "setPenStyle", "String",
                          QgsSymbolLayerUtils.decodePenStyle, QgsSymbolLayerUtils.encodePenStyle)
            elif isinstance(part, (QgsSimpleFillSymbolLayer, QgsSimpleMarkerSymbolLayer,
                                   QgsSvgMarkerSymbolLayer, QgsFontMarkerSymbolLayer)):
                set_value(property_key.FillColor, "fillColor", "setFillColor", "Color")
                set_value(property_key.StrokeColor, "strokeColor", "setStrokeColor", "Color")
                set_value(property_key.StrokeWidth, "strokeWidth", "setStrokeWidth", "Double", lambda n: max(0., n))
                if isinstance(part, (QgsSimpleMarkerSymbolLayer, QgsSvgMarkerSymbolLayer, QgsFontMarkerSymbolLayer)):
                    set_value(property_key.Size, "size", "setSize", "Double", lambda n: max(0., n))
                    set_value(property_key.Angle, "angle", "setAngle", "Double")
                if isinstance(part, (QgsSimpleFillSymbolLayer, QgsSimpleMarkerSymbolLayer)):
                    set_value(property_key.StrokeStyle, "strokeStyle", "setStrokeStyle", "String",
                              QgsSymbolLayerUtils.decodePenStyle, QgsSymbolLayerUtils.encodePenStyle)
                if isinstance(part, QgsSimpleFillSymbolLayer):
                    set_value(property_key.FillStyle, "brushStyle", "setBrushStyle", "String",
                              QgsSymbolLayerUtils.decodeBrushStyle, QgsSymbolLayerUtils.encodeBrushStyle)
            report_unresolved(props, used, definitions, "Symbol parameters not transferred: ", note)
        for key in used:
            props.setProperty(key, QgsProperty())
    return sym


def symbol_style(symbol, kind, context, layer_opacity, note, borders, markers, symbol_scale=1., boost=0.,
                 *, ms_outline_only=False):
    parts = [p for p in symbol.symbolLayers() if p.enabled()]
    opacity = layer_opacity * symbol.opacity()
    if not parts:
        if kind == "node":
            return {"icon-scale": "0"}
        return {**(polygon_fill(QColor(0, 0, 0, 0), 0) if kind == "area" else {}),
                "color": "#00000000", "width": "0 pt"}
    if kind == "node":
        return marker_style(symbol, context, layer_opacity, note, symbol_scale, boost)
    if kind == "line":
        lines = [p for p in parts if isinstance(p, QgsSimpleLineSymbolLayer)]
        end_flags = Qgis.MarkerLinePlacements(Qgis.MarkerLinePlacement.FirstVertex | Qgis.MarkerLinePlacement.LastVertex)
        end_parts = [p for p in parts if isinstance(p, QgsMarkerLineSymbolLayer)]
        for part in end_parts:
            placements = part.placements()
            endpoints = placements & end_flags
            if not endpoints or placements != endpoints or part.offset() or part.offsetAlongLine():
                note("Some line marker placements or offsets were not transferred.")
            if not endpoints or part.offset() or part.offsetAlongLine() or part.subSymbol() is None:
                continue
            marker = part.subSymbol()
            circle = QgsSimpleMarkerSymbolLayer.decodeShape("circle")[0]
            if part.rotateSymbols() and any(
                    not isinstance(item, QgsSimpleMarkerSymbolLayer) or item.shape() != circle
                    for item in marker.symbolLayers() if item.enabled()):
                note("Rotation of endpoint markers along the line was not transferred.")
            style = marker_style(marker, context, opacity, note, symbol_scale, boost)
            if "icon-image" in style:
                markers.append((style, endpoints, None))
        if not lines and end_parts and len(parts) == len(end_parts):
            return {"color": "#00000000", "width": "0 pt"}
        if not lines:
            note("An advanced line symbol was approximated with a solid line.")
            width = points(symbol.width(), symbol.outputUnit(), context, note) * symbol_scale
            return {"color": color(symbol.color(), opacity, boost=boost), "width": num(width, .1) + " pt"}
        painted = [line_style(p, context, opacity, note, symbol_scale, boost) for p in lines
                   if p.penStyle() != Qt.PenStyle.NoPen]
        if len(lines) + len(end_parts) != len(parts):
            note("Advanced layers of the line symbol could not be transferred.")
        if not painted:
            return {"color": "#00000000", "width": "0 pt"}
        for i, lower in enumerate(painted[:-1]):
            lower["z-index"] = str(i)
            borders.append(lower)
        out = painted[-1]
        if len(painted) > 1:
            out["z-index"] = str(len(painted) - 1)
        return out
    fills = [p for p in parts if isinstance(p, (QgsSimpleFillSymbolLayer, *PATTERN_FILLS))]
    supported = (QgsSimpleFillSymbolLayer, QgsSimpleLineSymbolLayer, QgsCentroidFillSymbolLayer, *PATTERN_FILLS)
    if any(not isinstance(p, supported) for p in parts):
        note("Unsupported polygon symbol layers were omitted rather than replaced with solid fill.")
    paint = fill_stack(fills, opacity, note, boost)
    strokes = []
    for part in parts:
        if isinstance(part, QgsCentroidFillSymbolLayer) and part.subSymbol() is not None:
            marker = part.subSymbol()
            if any(p.enabled() for p in marker.symbolLayers()):
                style = marker_style(marker, context, opacity, note, symbol_scale, boost)
                if "icon-image" in style:
                    markers.append((style, part.pointOnAllParts(), part.pointOnSurface()))
        elif isinstance(part, QgsSimpleLineSymbolLayer) and part.penStyle() != Qt.PenStyle.NoPen:
            strokes.append(line_style(part, context, opacity, note, symbol_scale, boost))
        elif isinstance(part, QgsSimpleFillSymbolLayer) and part.strokeStyle() != Qt.PenStyle.NoPen:
            width = max(.1, points(part.strokeWidth(), part.strokeWidthUnit(), context, note) * symbol_scale)
            ink = color(part.strokeColor(), opacity, boost=boost)
            stroke = {"color": ink, "width": num(width) + " pt"}
            style = part.strokeStyle()
            if style not in (Qt.PenStyle.SolidLine, *DASH):
                note("An unsupported dash pattern was exported as a solid stroke.")
            strokes.append(stroke_dashes(stroke, [v * width for v in DASH.get(style, ())], ink, note))
    # The primary outline belongs to the polygon style, including dash
    # settings. Additional strokes still use decorative open paths.
    strokes = [stroke for stroke in strokes
               if stroke.get("dashes-color", stroke["color"])[7:] != "00"]
    has_painted_fill = any(not isinstance(part, QgsSimpleFillSymbolLayer)
                           or (part.brushStyle() != Qt.BrushStyle.NoBrush and part.color().alpha() > 0)
                           for part in fills)
    # For MS, draw an unfilled area's ring as visible line geometry. Some
    # mobile viewers skip outlines on areas that have no painted fill.
    if strokes and (not ms_outline_only or has_painted_fill):
        native = strokes.pop(0)
        paint.update({key: native[key] for key in
                      ("color", "width", "dashes", "dashes-color", "dashes-width") if key in native})
    else:
        paint.update({"color": "#00000000", "width": "0 pt"})
    borders.extend(strokes)
    return paint


def line_endpoint_markers(shape, placements):
    rows = [shape["coordinates"]] if shape["type"] == "LineString" else shape["coordinates"]
    seen = set()
    for line in rows:
        if not line:
            continue
        for flag, candidate in ((Qgis.MarkerLinePlacement.FirstVertex, line[0]),
                                (Qgis.MarkerLinePlacement.LastVertex, line[-1])):
            key = tuple(candidate)
            if placements & flag and key not in seen:
                seen.add(key)
                yield {"type": "Point", "coordinates": candidate}


def polygon_border_lines(shape):
    """Use open paths for decorative strokes, preserving every edge of each ring."""
    polygons = [shape["coordinates"]] if shape["type"] == "Polygon" else shape["coordinates"]
    for polygon in polygons:
        for ring in polygon:
            if len(ring) < 4 or ring[0] != ring[-1]:
                continue
            midpoint = (len(ring) - 1) // 2
            for path in (ring[:midpoint + 1], ring[midpoint:]):
                yield {"type": "LineString", "coordinates": path}


def label_settings(settings, context, opacity, note, is_line=False):
    if settings is None or not settings.drawLabels:
        return None
    f = settings.format()
    font = f.font()
    props = QgsPropertyCollection(settings.dataDefinedProperties())
    dynamic = props.hasActiveProperties()
    keys = type(settings).Property
    definitions = settings.propertyDefinitions() if dynamic else {}
    line_settings = settings.lineSettings()
    anchor_keys = ("LineAnchorPercent", "LineAnchorClipping", "LineAnchorType", "LineAnchorTextPoint")
    optional_positions = {*anchor_keys, "PositionX", "PositionY"}
    point_generator = None
    if settings.geometryGeneratorEnabled:
        if settings.geometryGeneratorType == Qgis.GeometryType.Point:
            probe = QgsExpression(settings.geometryGenerator)
            if not probe.hasParserError() and probe.prepare(context.expressionContext()):
                point_generator = probe
            else:
                note("The label position expression could not be prepared.")
        else:
            note("Only point geometry generators are supported for exported label positions.")

    def label_style():
        ec = expression_copy(context) if dynamic or point_generator is not None else None
        used = set()

        def get(key, base, conversion):
            return override(props, keys[key], ec, base, conversion, used, note, definitions,
                            optional_aux=key in optional_positions) if dynamic else base

        visible = get("Show", True, "Bool")
        width = points(get("Size", f.size(), "Double"), f.sizeUnit(), context, note)
        alpha = max(0., min(1., get("FontOpacity", f.opacity() * 100, "Double") / 100))
        style = {"font-size": str(max(14, round(width * 1.3))),
                 "text-color": color(get("Color", f.color(), "Color"), alpha * opacity, brighten=False),
                 "font-stroke-width": "2 px",
                 "font-stroke-color": "#ffffff"}
        if get("Bold", font.bold(), "Bool"):
            style["font-weight"] = "bold"
        if get("Italic", font.italic(), "Bool"):
            style["font-style"] = "italic"
        anchor = None
        if visible and dynamic and all(props.isActive(int(getattr(keys[k], "value", keys[k])))
                                       for k in ("PositionX", "PositionY")):
            x = get("PositionX", float("nan"), "Double")
            y = get("PositionY", float("nan"), "Double")
            if math.isfinite(x) and math.isfinite(y):
                anchor = ("pin", x, y)
        if visible and anchor is None and point_generator is not None:
            generated = point_generator.evaluate(ec)
            if isinstance(generated, QgsGeometry) and not generated.isEmpty() and not generated.isMultipart() and generated.type() == Qgis.GeometryType.Point:
                xy = generated.asPoint()
                if math.isfinite(xy.x()) and math.isfinite(xy.y()):
                    anchor = ("pin", xy.x(), xy.y())
            if anchor is None:
                note("The label position expression did not return one valid point; default placement was used.")
        if anchor is not None and dynamic:
            used.update(int(getattr(keys[k], "value", keys[k])) for k in anchor_keys)
        elif visible and is_line and (
            line_settings.lineAnchorPercent() != 0.5
            or line_settings.anchorType() == QgsLabelLineSettings.AnchorType.Strict
            or line_settings.anchorTextPoint().name != "FollowPlacement"
            or (dynamic and any(props.isActive(int(getattr(keys[k], "value", keys[k]))) for k in anchor_keys))
        ):
            default_clipping = ("entire" if line_settings.anchorClipping() == QgsLabelLineSettings.AnchorClipping.UseEntireLine
                                else "visible")
            default_type = ("strict" if line_settings.anchorType() == QgsLabelLineSettings.AnchorType.Strict else "hint")
            text_point_name = line_settings.anchorTextPoint().name
            default_text_point = {"StartOfText": "start", "CenterOfText": "center",
                                  "EndOfText": "end"}.get(text_point_name, "follow")
            fraction = max(0., min(1., get("LineAnchorPercent", line_settings.lineAnchorPercent(), "Double")))
            clipping = get("LineAnchorClipping", default_clipping, "String").strip().casefold()
            kind = get("LineAnchorType", default_type, "String").strip().casefold()
            text_point = get("LineAnchorTextPoint", default_text_point, "String").strip().casefold()
            if text_point == "follow":
                text_point = "start" if fraction < .25 else "end" if fraction > .75 else "center"
            anchor = ("line", fraction, clipping != "entire", text_point, kind)
        # The export intentionally gives every visible label a thin white
        # outline instead of inheriting the varied QGIS halo styles.
        if dynamic:
            used.update(int(getattr(k, "value", k)) for name, k in keys.__members__.items()
                        if name.startswith("Buffer"))
        if dynamic and visible:
            report_unresolved(props, used, definitions, "Label parameters not transferred: ", note)
        return (style, anchor) if visible and alpha * opacity > 0 else ({}, None)

    per_feature = dynamic or point_generator is not None
    static_style = label_style() if not per_feature else None
    style_for = label_style if per_feature else lambda: static_style
    if settings.isExpression:
        exp = QgsExpression(settings.fieldName)
        if exp.hasParserError() or not exp.prepare(context.expressionContext()):
            note("A label expression could not be prepared.")
            return None
        return lambda feature: exp.evaluate(context.expressionContext()), style_for
    field = settings.fieldName
    return lambda feature: feature.attribute(field), style_for


def rules_in_tree(rule):
    yield rule
    for child in rule.children():
        yield from rules_in_tree(child)


def label_setup(layer, context, opacity, note):
    if not layer.labelsEnabled() or layer.labeling() is None:
        return lambda _feature: []
    lab = layer.labeling()
    is_line = layer.geometryType() == Qgis.GeometryType.Line
    if lab.type() == "simple":
        spec = label_settings(lab.settings(), context, opacity, note, is_line)
        return lambda _feature: [spec] if spec else []
    if not isinstance(lab, QgsRuleBasedLabeling):
        note("This labeling type is not supported.")
        return lambda _feature: []
    ec = context.expressionContext()
    scale = context.rendererScale()

    def compile_rule(rule):
        low, high = rule.maximumScale(), rule.minimumScale()
        if scale > 0 and ((low > 0 and scale < low) or (high > 0 and scale >= high)):
            return lambda: (False, [])
        expression = None
        if not rule.isElse() and rule.filterExpression().strip():
            expression = QgsExpression(rule.filterExpression())
            if expression.hasParserError() or not expression.prepare(ec):
                note("A label rule could not be evaluated.")
                return lambda: (False, [])
        active = rule.active()
        settings = rule.settings()
        spec = label_settings(settings, context, opacity, note, is_line) if active else None
        children = [(child.isElse(), compile_rule(child)) for child in rule.children()]

        def evaluate():
            if expression is not None:
                value = safe_value(expression.evaluate(ec))
                if expression.hasEvalError():
                    note("A label rule could not be evaluated.")
                    return False, []
                if not value or (isinstance(value, str) and value.casefold() in ("false", "0")):
                    return False, []
            if not active:
                return True, []  # a matching disabled rule still suppresses ELSE
            candidates = [spec] if spec else []
            matched = False
            for is_else, child in children:
                if not is_else:
                    accepted, labels = child()
                    matched |= accepted
                    candidates.extend(labels)
            if not matched:
                for is_else, child in children:
                    if is_else:
                        accepted, labels = child()
                        matched |= accepted
                        candidates.extend(labels)
            return matched or settings is not None, candidates

        return evaluate

    root = compile_rule(lab.rootRule())
    return lambda _feature: root()[1]


def label_anchor(coords, transform, note):
    if coords is None:
        return None
    try:
        # QGIS evaluates a pinned X/Y pair in the source layer CRS.
        point = transform.transform(QgsPointXY(*coords))
        x, y = point.x(), point.y()
        if not (math.isfinite(x) and math.isfinite(y) and -180 <= x <= 180 and -90 <= y <= 90):
            raise ValueError("Invalid label anchor.")
        return [round(x, 8), round(y, 8)]
    except (QgsCoordinateError, RuntimeError, ValueError):
        note("A pinned label could not be positioned; automatic placement was used.")
        return None


def line_label_anchor(geom, fraction, clip, text_point, anchor_type, title, style,
                      to_map, map_to_wgs, map_settings, note):
    """Freeze a QGIS line-anchor fraction at export time."""
    try:
        line = QgsGeometry(geom)
        line.convertToStraightSegment()
        if line.transform(to_map) != 0:
            raise ValueError("Line label transformation failed.")
        map_extent = map_settings.visibleExtent()
        if clip and not map_extent.isEmpty():
            clipped = line.intersection(QgsGeometry.fromRect(map_extent))
            if not clipped.isEmpty() and clipped.type() == Qgis.GeometryType.Line and clipped.length() > 0:
                line = clipped
        parts = line.asGeometryCollection() if line.isMultipart() else [line]
        parts = [(part, part.length()) for part in parts if not part.isEmpty() and part.length() > 0]
        if not parts:
            return None
        remaining = sum(length for _, length in parts) * fraction
        for i, (part, length) in enumerate(parts):
            if remaining <= length or i == len(parts) - 1:
                distance = max(0., min(length, remaining))
                if text_point in {"start", "end"} and map_settings.mapUnitsPerPixel() > 0:
                    font = QFont()
                    font.setPixelSize(int(style["font-size"]))
                    font.setBold(style.get("font-weight") == "bold")
                    font.setItalic(style.get("font-style") == "italic")
                    metrics = QFontMetricsF(font)
                    width = max((metrics.horizontalAdvance(row) for row in title.splitlines()), default=0)
                    half_width = .5 * width * map_settings.mapUnitsPerPixel()
                    step = min(length * .01, map_settings.mapUnitsPerPixel())
                    before = part.interpolate(max(0., distance - step))
                    after = part.interpolate(min(length, distance + step))
                    if not before.isEmpty() and not after.isEmpty():
                        to_pixel = map_settings.mapToPixel()
                        a = to_pixel.transform(QgsPointXY(before.asPoint()))
                        b = to_pixel.transform(QgsPointXY(after.asPoint()))
                        # Keep the text upright even if the line was digitized right to left.
                        forward = b.x() > a.x() or (b.x() == a.x() and b.y() < a.y())
                        sign = 1 if (text_point == "start") == forward else -1
                        distance = max(0., min(length, distance + sign * half_width))
                point = part.interpolate(distance)
                if not point.isEmpty():
                    if anchor_type != "strict":
                        note("Suggested line label anchors are fixed at export; automatic repositioning may differ.")
                    return label_anchor((point.asPoint().x(), point.asPoint().y()), map_to_wgs, note)
                break
            remaining -= length
    except (ValueError, RuntimeError, QgsCoordinateError):
        note("A line label anchor could not be exported; automatic placement was used.")
        return None
    note("A line label anchor could not be exported; automatic placement was used.")
    return None


def safe_value(value):
    if QgsVariantUtils.isNull(value):
        return None
    if isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (QDate, QDateTime, QTime)):
        return value.toString(Qt.DateFormat.ISODate)
    if isinstance(value, (tuple, list)):
        return [safe_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): safe_value(v) for k, v in value.items()}
    if isinstance(value, (bytes, QByteArray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    return str(value)


def stringify(value):
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else str(value)


GENERATED_DEFAULT = re.compile(
    r"\b(?:nextval|uuid_generate_v\d|gen_random_uuid|uuid|now)\s*\("
    r"|\b(?:current_timestamp|current_date|current_time|autogenerate|autoincrement)\b",
    re.IGNORECASE,
)


LABEL_BREAK_TAGS = frozenset(("p", "div", "section", "article", "li", "ul", "ol",
                              "blockquote", "pre", "tr", "h1", "h2", "h3", "h4", "h5", "h6"))
LABEL_HTML_TAGS = LABEL_BREAK_TAGS | frozenset(("br", "b", "strong", "i", "em", "span",
    "font", "u", "s", "strike", "sub", "sup", "small", "big", "a", "img", "table",
    "td", "th", "code", "body", "html", "style", "script"))
LABEL_HTML = re.compile(r"</?(?:" + "|".join(sorted(LABEL_HTML_TAGS)) + r")(?=[\s/>])[^>]*>", re.I)


class LabelPlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.ignored = None

    def handle_starttag(self, tag, attrs):
        if self.ignored:
            return
        if tag in ("style", "script"):
            self.ignored = tag
        elif tag in LABEL_BREAK_TAGS or tag == "br":
            self.parts.append("\n")
        elif tag in ("td", "th") and self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append(" ")
        elif tag == "img":
            self.parts.append(dict(attrs).get("alt") or "")
        elif tag not in LABEL_HTML_TAGS:
            self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored:
                self.ignored = None
        elif tag in LABEL_BREAK_TAGS:
            self.parts.append("\n")
        elif tag not in LABEL_HTML_TAGS:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.ignored:
            self.parts.append(data)


def plain_label(text):
    """Convert formatted captions only, leaving raw source attributes unchanged."""
    if not LABEL_HTML.search(text):
        return text
    parser = LabelPlainText()
    parser.feed(text)
    parser.close()
    combined = "".join(parser.parts)
    lines = [line.strip() for line in combined.splitlines()]
    return "\n".join(line for line in lines if line)


def description_fields(layer):
    """Use source fields, excluding provider-generated values and virtual fields."""
    fields = layer.fields()
    provider = layer.dataProvider()
    primary = set(provider.pkAttributeIndexes())
    # OGR also exposes the original feature ID of formats such as GeoPackage
    # as an attribute. Use the provider's primary-key metadata, not a
    # blanket blacklist of names: an ordinary business ID must survive.
    origin = Qgis.FieldOrigin
    for index, field in enumerate(fields):
        source = fields.fieldOrigin(index)
        if source not in (origin.Provider, origin.Edit):
            continue
        if source == origin.Provider:
            provider_index = fields.fieldOriginIndex(index)
            default = provider.defaultValueClause(provider_index)
            ogr_fid = (provider.name() == "ogr" and provider_index in primary
                       and field.name().casefold() in ("fid", "ogc_fid") and field.isNumeric())
            if ogr_fid or (default and GENERATED_DEFAULT.match(default.lstrip(" ("))):
                continue
        default = layer.defaultValueDefinition(index)
        if default.isValid() and GENERATED_DEFAULT.match(default.expression().lstrip(" (")):
            continue
        yield field.name(), layer.attributeAlias(index).strip() or field.name()


def description(attributes, fields):
    rows = []
    for key, title in fields:
        value = stringify(attributes.get(key)).strip()
        if value:
            rows.append(f"{title}: {value}")
    return "\n".join(rows)


def geojson(geom, transform):
    geom = QgsGeometry(geom)
    geom.convertToStraightSegment()
    if geom.transform(transform) != 0:
        raise ValueError("Geometry transformation failed.")
    # RFC 7946 ring orientation; polygon holes and multipart geometry remain vector.
    if hasattr(geom, "forcePolygonCounterClockwise"):
        if geom.type() == Qgis.GeometryType.Polygon:
            geom = geom.forcePolygonCounterClockwise()
    result = json.loads(geom.asJson(8))
    if result.get("type") not in SELECTOR:
        raise ValueError("Unsupported geometry type.")
    return result


def style_signature(symbol, kind):
    # QGIS symbol properties can contain nested QVariantMaps (for example,
    # dynamic SVG parameters). A sorted tuple of items does not hash those
    # nested values. Serialize the entire map deterministically instead.
    return kind, symbol.opacity(), tuple(
        (part.layerType(), part.enabled(),
         json.dumps(safe_value(part.properties()), sort_keys=True,
                    ensure_ascii=True, allow_nan=False, separators=(",", ":")),
         style_signature(part.subSymbol(), "line" if isinstance(part, QgsLinePatternFillSymbolLayer) else "node")
         if isinstance(part, (QgsCentroidFillSymbolLayer, QgsMarkerLineSymbolLayer, *PATTERN_FILLS)) and part.subSymbol() is not None else ())
        for part in symbol.symbolLayers()
    )


def area_markers(shape, per_part, inside):
    parts = [shape["coordinates"]] if shape["type"] == "Polygon" else shape["coordinates"]
    polygons = [QgsGeometry.fromPolygonXY([[QgsPointXY(*c[:2]) for c in ring] for ring in rings])
                for rings in parts]
    if polygons and not per_part:
        polygons = [max(polygons, key=lambda geom: geom.area())]
    for polygon in polygons:
        point = polygon.pointOnSurface() if inside else polygon.centroid()
        if not point.isEmpty():
            xy = point.asPoint()
            yield {"type": "Point", "coordinates": [round(xy.x(), 8), round(xy.y(), 8)]}


def custom_text(expression, context, note, warning):
    """Return None on failure; a successful NULL is intentional empty text."""
    if not expression.strip():
        return lambda: None
    compiled = QgsExpression(expression)
    if compiled.hasParserError() or not compiled.prepare(context):
        note(warning)
        return lambda: None

    def evaluate():
        result = compiled.evaluate(context)
        if compiled.hasEvalError():
            note(warning)
            return None
        return stringify(safe_value(result))

    return evaluate


def export_layers(path, name, layers, map_settings, selected_only=False, progress=None, *,
                  show_labels=True, extra_transparency=0, layer_options=None, trace=None,
                  symbol_percent=0, text_percent=0, layer_scales=None, layer_text=None):
    """Export selected layer objects, using the active renderer and map scale."""
    kmz = Path(path).suffix.casefold() == ".kmz"
    if not -100 <= extra_transparency <= 100:
        raise ValueError("Additional transparency must be between -100 and +100%.")
    layer_options = layer_options or {}
    if any(not -100 <= percent <= 100 for _, percent in layer_options.values()):
        raise ValueError("Additional transparency must be between -100 and +100%.")
    layer_scales = layer_scales or {}
    layer_text = layer_text or {}
    if any(not (-90 <= a <= 200 and -90 <= b <= 200)
           for a, b in [(symbol_percent, text_percent), *layer_scales.values()]):
        raise ValueError("Export scaling must be between -90 and +200%.")
    project = QgsProject.instance()
    target = QgsCoordinateReferenceSystem("EPSG:4326")
    map_crs = map_settings.destinationCrs()
    if not map_crs.isValid():
        map_crs = target
    map_to_wgs = QgsCoordinateTransform(map_crs, target, project)
    field_names = {field.name() for layer in layers for field in layer.fields()}
    prefix = "q2g_"
    while any(field.startswith(prefix) for field in field_names):
        prefix += "x_"
    styles = Styles(prefix)
    warnings = set()
    skipped = {"no_geometry": 0, "filtered": 0, "invalid": 0}
    total = sum(
        max(0, layer.selectedFeatureCount() if selected_only else layer.featureCount())
        for layer in layers
    )
    processed = exported = 0
    mark_count = endpoint_count = border_count = anchor_count = 0

    def report(message, level="info"):
        if trace is not None:
            trace(message, level)

    def stream():
        nonlocal processed, exported, mark_count, endpoint_count, border_count, anchor_count
        for rank, layer in enumerate(reversed(layers)):  # top layer in QGIS gets the highest layer number
            draw_labels, percent = layer_options.get(layer.id(), (show_labels, extra_transparency))
            opacity_factor = 1 - max(0, percent) / 100
            boost = max(0, -percent) / 100
            symbol_change, text_change = layer_scales.get(layer.id(), (symbol_percent, text_percent))
            symbol_scale = 1 + symbol_change / 100
            text_scale = 1 + text_change / 100
            label = layer.name()
            records = layer.selectedFeatureCount() if selected_only else layer.featureCount()
            report(f"Layer: {label}; CRS: {layer.crs().authid() or 'custom / unspecified'}; "
                   f"features: {records if records >= 0 else 'unknown'}; "
                   f"map labels: {'on' if draw_labels else 'off'}; extra transparency: {percent:+}%; "
                   f"symbol size: {symbol_change:+}%; text size: {text_change:+}%.")
            layer_exported = exported
            layer_skipped = dict(skipped)
            logged_geometry_errors = 0
            def note(message):
                entry = (label, message)
                if entry not in warnings:
                    warnings.add(entry)
                    report(f"{label}: {message}", "warning")
            if not layer.crs().isValid():
                raise MissingCRS(layer.name())
            transform = QgsCoordinateTransform(layer.crs(), target, project)
            to_map = QgsCoordinateTransform(layer.crs(), map_crs, project)
            context = QgsRenderContext.fromMapSettings(map_settings)
            expressions = QgsExpressionContext()
            expressions.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
            expressions.appendScope(QgsExpressionContextUtils.mapSettingsScope(map_settings))
            context.setExpressionContext(expressions)
            label_expression, description_expression = layer_text.get(layer.id(), ("", ""))
            expressions = context.expressionContext()
            expressions.setFields(layer.fields())
            labels_for = label_setup(layer, context, layer.opacity(), note)
            label_override = custom_text(label_expression, expressions, note,
                "The custom label could not be evaluated; the QGIS label was used.")
            desc_override = custom_text(description_expression, expressions, note,
                "The custom description could not be evaluated; default details were used.")
            default_label = (label_settings(QgsPalLayerSettings(), context, layer.opacity(), note)[1]
                             if label_expression.strip() else None)
            detail_fields = list(description_fields(layer))
            names = {field.name().casefold(): field.name() for field in layer.fields()}
            source = layer.renderer()
            scale_fallback = None
            if source is None or source.type() not in RENDERERS:
                renderer = None
                note("This renderer is not supported; a generic symbol was used.")
            else:
                renderer = source.clone()
                if source.type() == "RuleRenderer":
                    if any(rule.minimumScale() or rule.maximumScale()
                           for rule in rules_in_tree(renderer.rootRule())):
                        scale_fallback = source.clone()
                        for rule in rules_in_tree(scale_fallback.rootRule()):
                            rule.setMinimumScale(0)
                            rule.setMaximumScale(0)
            default_symbol = QgsSymbol.defaultSymbol(layer.geometryType())
            request = QgsFeatureRequest()
            if selected_only:
                request.setFilterFids(layer.selectedFeatureIds())
            cache = {}
            if renderer is not None:
                renderer.startRender(context, layer.fields())
            if scale_fallback is not None:
                scale_fallback.startRender(context, layer.fields())
            try:
                for feature in layer.getFeatures(request):
                    processed += 1
                    if progress and (processed == 1 or processed % 32 == 0):
                        progress(processed, total)
                    geometry = feature.geometry()
                    if geometry.isEmpty():
                        skipped["no_geometry"] += 1
                        continue
                    context.expressionContext().setFeature(feature)
                    choices = renderer.originalSymbolsForFeature(feature, context) if renderer is not None else [default_symbol]
                    choices = [sym for sym in choices if sym is not None]
                    if not choices and scale_fallback is not None:
                        choices = [sym for sym in scale_fallback.originalSymbolsForFeature(feature, context)
                                   if sym is not None]
                        if choices:
                            note("Some features were exported using styles outside the current QGIS scale.")
                    if not choices:
                        skipped["filtered"] += 1
                        continue
                    if len(choices) > 1:
                        note("Features with multiple matching rules use the topmost symbol.")
                    sym = resolved_symbol(choices[-1], context, note)
                    try:
                        shape = geojson(geometry, transform)
                    except (ValueError, RuntimeError, QgsCoordinateError) as error:
                        skipped["invalid"] += 1
                        if logged_geometry_errors < 10:
                            report(f"{label}: geometry skipped for feature ID {feature.id()} "
                                   f"({type(error).__name__}).", "warning")
                            logged_geometry_errors += 1
                        continue
                    kind = SELECTOR[shape["type"]]
                    attributes = {prefix + "layer": layer.name()}
                    attributes.update((k, safe_value(v)) for k, v in feature.attributeMap().items())
                    labels = []
                    custom_caption = label_override()
                    specs = labels_for(feature)
                    if custom_caption and not specs:
                        specs = [(None, default_label)]
                    for label_fn, style_for in specs:
                        try:
                            caption = (custom_caption if custom_caption is not None else
                                       stringify(safe_value(label_fn(feature))))
                            caption = plain_label(caption)
                            if caption.strip():
                                label_paint, coords = style_for() if draw_labels else ({}, None)
                                labels.append((caption, label_paint, coords))
                        except (KeyError, ValueError, RuntimeError):
                            note("One or more labels could not be evaluated.")
                    visible_labels = [item for item in labels if item[1]]
                    caption = (visible_labels or labels or [("", {}, None)])[0][0]
                    groups = {}
                    for title, label_style, anchor_settings in visible_labels:
                        if text_change:
                            label_style = {**label_style,
                                "font-size": str(max(1, round(int(label_style["font-size"]) * text_scale))),
                                "font-stroke-width": f"{min(4, max(1, round(2 * text_scale)))} px"}
                        anchor = None
                        if anchor_settings is not None:
                            if anchor_settings[0] == "pin":
                                anchor = label_anchor(anchor_settings[1:], transform, note)
                            elif kind == "line":
                                anchor = line_label_anchor(geometry, *anchor_settings[1:], title, label_style,
                                                           to_map, map_to_wgs, map_settings, note)
                        key_coords = tuple(anchor) if anchor is not None else None
                        titles, chosen_style = groups.setdefault(key_coords, ([], label_style))
                        if title not in titles:
                            titles.append(title)
                            if label_style != chosen_style:
                                note("Labels at the same position were combined using the first label style.")
                    main_titles, main_label_style = groups.pop(None, ([], {}))
                    key = style_signature(sym, kind) + (tuple(sorted(main_label_style.items())),)
                    if key not in cache:
                        border_declarations = []
                        marker_declarations = []
                        declarations = symbol_style(sym, kind, context, layer.opacity() * opacity_factor,
                                                    note, border_declarations, marker_declarations, symbol_scale, boost,
                                                    ms_outline_only=not kmz)
                        declarations["layer"] = str(rank)
                        if kmz:
                            if "dashes" in declarations or any("dashes" in part for part in border_declarations):
                                note("KMZ uses solid lines for dashed strokes.")
                            if kind == "area" and is_pattern(declarations):
                                note("KMZ uses a flat translucent fill for patterned areas.")
                        if caption and main_label_style:
                            declarations.update(main_label_style)
                            declarations["text"] = f"eval(tag('{prefix}label'))"
                            if kind in ("node", "area"):
                                declarations["text-allow-overlap"] = "true"
                        border_styles = []
                        for z, border in enumerate(border_declarations, 1):
                            border["layer"] = str(rank)
                            border.setdefault("z-index", str(z))
                            border_styles.append(styles.add("line", border))
                        marker_styles = []
                        for marker, per_part, inside in marker_declarations:
                            marker["layer"] = str(rank)
                            marker_styles.append((styles.add("node", marker), per_part, inside))
                        cache[key] = styles.add(kind, declarations), border_styles, marker_styles
                    attributes[styles.key], border_styles, marker_styles = cache[key]
                    attributes[prefix + "label"] = "\n".join(main_titles) if main_titles else caption
                    attributes[prefix + "name"] = (caption if caption.strip() else
                        plain_label(stringify(attributes.get(names.get("name", "")))).strip() or layer.name())
                    custom_description = desc_override()
                    if custom_description is None:
                        custom_description = description(attributes, detail_fields)
                    attributes[prefix + "description"] = "\n".join(filter(None, (
                        layer.name().strip(), custom_description)))
                    exported += 1
                    yield {"type": "Feature", "geometry": shape, "properties": attributes}
                    for anchor, (titles, anchor_style) in groups.items():
                        anchor_count += 1
                        text_style = styles.add("node", {**anchor_style, "layer": str(rank),
                            "icon-scale": "0", "text": f"eval(tag('{prefix}label'))",
                            "text-allow-overlap": "true"})
                        yield {"type": "Feature", "geometry": {"type": "Point", "coordinates": list(anchor)},
                               "properties": {styles.key: text_style, prefix + "label": "\n".join(titles)}}
                    if border_styles:
                        if kind == "area":
                            strokes = list(polygon_border_lines(shape))
                        else:
                            strokes = [shape]
                        for style in border_styles:
                            for stroke in strokes:
                                border_count += 1
                                yield {"type": "Feature", "geometry": stroke, "properties": {styles.key: style}}
                    for style, per_part, inside in marker_styles:
                        points_for_style = (line_endpoint_markers(shape, per_part) if kind == "line"
                                            else area_markers(shape, per_part, inside))
                        for point in points_for_style:
                            if kind == "line":
                                endpoint_count += 1
                            else:
                                mark_count += 1
                            yield {"type": "Feature", "geometry": point, "properties": {
                                styles.key: style, prefix + "name": attributes[prefix + "name"],
                                prefix + "description": attributes[prefix + "description"]}}
            finally:
                if scale_fallback is not None:
                    scale_fallback.stopRender(context)
                if renderer is not None:
                    renderer.stopRender(context)
            report(f"{label}: exported {exported - layer_exported}; "
                   f"no geometry: {skipped['no_geometry'] - layer_skipped['no_geometry']}; "
                   f"hidden: {skipped['filtered'] - layer_skipped['filtered']}; "
                   f"invalid: {skipped['invalid'] - layer_skipped['invalid']}; "
                   f"style rules: {len(cache)}.")
        if progress:
            progress(processed, total)
    iterator = stream()
    try:
        if kmz:
            report("Writing KMZ file (KML and embedded icons).")
            write_kmz(path, name, iterator, styles)
        else:
            report("Writing MS file (GeoJSON and style rules).")
            write_ms(path, name, iterator, styles)
        report(f"File committed: {exported} source features, {border_count} decorative outlines, "
               f"{mark_count} polygon marker points; {anchor_count} pinned labels; "
               f"{endpoint_count} line endpoint markers.")
    finally:
        iterator.close()
    return exported, skipped, sorted(warnings)


# Defined by QGIS in supported builds; keep error handling narrow.
from qgis.core import QgsCsException as QgsCoordinateError
