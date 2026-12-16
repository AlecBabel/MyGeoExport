# MyGeoExport for QGIS

Export point, line and polygon layers to an offline MS or KMZ file.
MS embeds WGS 84 GeoJSON with attributes, MapCSS styles and point images.
Export requires no server, account or extra Python packages.

## Install and use
The plugin uses the QGIS interface language. Its interface is available in
Ukrainian and English; other QGIS languages use the English fallback.

If you installed version 0.1.4 or earlier, uninstall that version in the QGIS
Plugin Manager first. The new plugin has a different internal identifier.

1. In QGIS open **Plugins → Manage and Install Plugins → Install from ZIP**.
2. Select the plugin ZIP. Then use **Plugins → MyGeoExport → Export layers…**.
3. Tick layers in the **Export** column or click **Select all** to include points, lines
   and polygons together. Optionally export only their selected features.
   Map labels are off by default; turn them on for each layer in its **Label** expression dialog.
   Use the **ε** buttons in the separate **Label** and **Description**
   columns to open the QGIS expression builder, with a suggested formula
   based on the layer's label or eligible source fields. For example, use `upper("name")` or
   `concat('Category: ', "class")`. Expressions run separately for each feature.
   Choose **Use default** to restore the QGIS label or the default attribute description.
   Custom descriptions keep the bare layer name on the first line.
   Settings are remembered in the QGIS profile after a successful export.
   Set **Transparency** independently for each layer.
   Under **Scale, %**, use **Symbols** and **Text** in each layer's row to independently enlarge
   or shrink its symbols and labels. Zero keeps the default export size.
4. Choose **.ms** or **.kmz** above the layer table, then save the export. The result has an **Open folder**
   button for the destination directory.

Install the plugin ZIP in QGIS. Import the exported map in a viewer that supports the chosen format.
KMZ embeds a KML document and local PNG icons. It exports dashed strokes as solid lines
and patterned polygon fills as flat translucent colours. Exact label placement depends on the viewer.

Point icons and polygon centroid markers are embedded as SVG rather than
linked to local QGIS files.

In the QGIS Layers panel, right-click a selected layer and choose **Export
layer…**. With multiple vector layers selected, choose **Export selected
layers…** to save them together in one file.

Open **Plugins → MyGeoExport → Export log…** or use **Export log…** in the
result window to review the current session's steps, layer settings, feature
counts, warnings and technical errors. **Copy log** copies the visible
diagnostics. Messages also appear under **MyGeoExport** in QGIS Log Messages.

## What transfers
- Points, lines, polygons, multipart shapes and polygon holes remain vectors.
  Coordinates are converted to WGS 84 without changing the original layer.
- Single, categorized, graduated and rule-based renderers. Rules run at the
  current QGIS scale. If several rules match, the last matching symbol is used.
- Embedded point images, line colour/width and common dashes, polygon fills
  and borders, basic layer opacity and simple field/expression labels with halo.
  Translucent polygon fills use inline SVG tiles with explicit opacity; their
  geometry and outlines remain vector.
- Standard hatched or stacked simple fills are exported as SVG tiles. Dashed
  polygon outlines follow all rings, including holes. Rule-based labels use
  the active QGIS scale and the first matching nonempty label per feature
  (including ELSE rules). Pinned X/Y positions become label-only points after
  transformation from the source layer CRS to WGS 84; original geometry stays
  unchanged. The target viewer still controls exact text alignment.
- Multiple rule labels can use different fractions along a line. Label
  anchors are fixed at export time; the **visible** option uses the current
  QGIS map extent, with a full-line fallback for off-screen features. Labels
  at the same anchor are combined. Basic stacked line strokes remain
  separately styled; advanced symbol layers can still be simplified.
- Exported point symbols, strokes and fills are blended 20% toward white,
  without changing their alpha or editing any source layers. Label colours
  stay unchanged for legibility.
- Common data-defined settings are evaluated for each feature before export:
  symbol opacity, basic fills and strokes, simple marker size and rotation,
  and label visibility, colour, size, emphasis and opacity. Exported labels
  use a consistent thin white outline.
- The QGIS label supplies the exported object's title; if no label is
  available, the title uses the name field, then the layer name. Turning off map
  labels does not remove object titles. Negative transparency adjustments make painted symbols more opaque, positive values
  make them more transparent, and 0% keeps the export preset. Areas without paint
  and label opacity are unaffected.
- Details list the bare source layer name first, then nonempty source attributes. QGIS
  field aliases are honored. Provider-generated IDs and recognized automatic
  defaults, virtual fields and joins are omitted from the visible description.
  Source attributes are still embedded in the GeoJSON: this is not a privacy
  filter. Remove any confidential fields from a copy of the layer before export.

Advanced pattern symbol layers, gradients, geometry generators, blend modes,
unsupported data-defined settings and advanced label placement are not transferred exactly. The plugin reports
simplifications. Check the overlay in the mobile app before distributing it.

## License

Plugin code: GPL-3.0-or-later. See [LICENSE](LICENSE).
The logo lettering is based on The Nautigal Bold; see
[third-party notices](THIRD_PARTY_NOTICES.md) and the
[original font license](licenses/OFL-The-Nautigal.txt).
No font installation is required.
