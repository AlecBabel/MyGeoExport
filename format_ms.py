# SPDX-License-Identifier: GPL-3.0-or-later

"""Self-contained .ms overlay, independent of QGIS."""
from html import escape
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


class NoDrawableFeatures(ValueError):
    pass


def xml_text(text):
    return "".join(c for c in str(text) if c in "\t\r\n" or
                   0x20 <= ord(c) <= 0xD7FF or 0xE000 <= ord(c) <= 0xFFFD or
                   0x10000 <= ord(c) <= 0x10FFFF)


def cdata(text):
    return "<![CDATA[" + text.replace("]]>", "]]]]><![CDATA[>") + "]]>"


COMPACT_LENGTH_PROPERTIES = {
    "width", "dashes-width", "casing-width", "outline-width",
    "font-stroke-width", "offset",
}
LENGTH_TOKEN = re.compile(r"([+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+))\s+(pt|px|m)\Z")


def css_value(property_name, value):
    # Keep each numeric length a single token for readers that split on spaces.
    if property_name in COMPACT_LENGTH_PROPERTIES:
        return LENGTH_TOKEN.sub(r"\1\2", value)
    return value


class Styles:
    def __init__(self, prefix):
        if not re.fullmatch(r"[a-z][a-z0-9_]*", prefix):
            raise ValueError("Invalid property prefix")
        self.prefix = prefix
        self.key = prefix + "style"
        self._keys = {}

    def add(self, selector, declarations):
        if selector not in ("node", "line", "area"):
            raise ValueError("Invalid style selector")
        key = selector, tuple(declarations.items())
        if key not in self._keys:
            self._keys[key] = f"s{len(self._keys) + 1}"
        return self._keys[key]

    def css(self):
        p = self.prefix
        blocks = [f"* {{\n  details-text: eval(tag('{p}name'));\n"
                  f"  details-description: eval(tag('{p}description'));\n}}"]
        for (selector, declarations), style_id in self._keys.items():
            lines = "\n".join(f"  {k}: {css_value(k, v)};" for k, v in declarations)
            blocks.append(f"{selector}[{self.key}={style_id}] {{\n{lines}\n}}")
        return "\n\n".join(blocks) + "\n"

    def definitions(self):
        return ((style_id, selector, dict(declarations))
                for (selector, declarations), style_id in self._keys.items())


def write_ms(path, name, feature_stream, styles):
    """Stream features to a temporary file, then replace output only on success."""
    path = Path(path)
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                dir=path.parent, prefix=".guru-export-", delete=False) as f:
            temp_path = Path(f.name)
            f.write('<?xml version="1.0" encoding="UTF-8"?>\n<customMapSource overlay="true">\n')
            f.write("  <name>" + escape(xml_text(name), quote=False) + "</name>\n")
            f.write('  <geojson><![CDATA[{"type":"FeatureCollection","features":[\n')
            count = 0
            for feature in feature_stream:
                if count:
                    f.write(",\n")
                encoded = json.dumps(feature, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
                f.write(encoded.replace("]]>", "]]]]><![CDATA[>"))
                count += 1
            if not count:
                raise NoDrawableFeatures("No drawable features in the selected layers.")
            f.write("\n]}]]></geojson>\n")
            f.write("  <style>" + cdata(styles.css()) + "</style>\n</customMapSource>\n")
        os.replace(temp_path, path)
        return count
    finally:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()
