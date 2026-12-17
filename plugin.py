# SPDX-License-Identifier: GPL-3.0-or-later

from collections import deque
from pathlib import Path
from time import monotonic
import sys
import traceback

from qgis.PyQt.QtCore import QDateTime, QPointF, QRect, QRectF, QSize, Qt, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QColor, QDesktopServices, QFont, QFontDatabase, QFontMetrics, QIcon, QPainter, QPalette, QPen, QPolygonF, QTextCursor
from qgis.PyQt.Qsci import QsciScintilla
from qgis.PyQt.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QHeaderView, QMessageBox, QPlainTextEdit, QProgressDialog, QPushButton,
    QSpinBox, QSplitter, QStyle, QStyleOptionHeader, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)
try:
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction

from qgis.core import (
    Qgis, QgsApplication, QgsExpression, QgsMessageLog, QgsProject, QgsSettings, QgsVectorLayer,
)
from qgis.gui import QgsExpressionBuilderDialog

from .exporter import Cancelled, MissingCRS, description_fields, export_layers
from .format_ms import NoDrawableFeatures


PLUGIN_NAME = "MyGeoExport"
DEFAULT_TRANSPARENCY_CHANGE = -20


def window_colors():
    dark = QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
    return (
        ("#1b1e1a", "#242821", "#30362b", "#293025", "#eef0e5", "#c0c6b7", "#6b735f",
         "#414936", "#2d3629", "#2d312a", "#a8aea1", "#ced5a7", "#4b5b34", "#53663a", "#e4c777")
        if dark else
        ("#e8eae1", "#f6f7f0", "#edf0e5", "#ecefe4", "#24291f", "#525b49", "#7c8570",
         "#dee4d3", "#d4dcc7", "#dfe3d8", "#555f51", "#3d542d", "#455731", "#3d4f29", "#765105")
    )


def style_window(window):
    dark = QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
    canvas, panel, field, stripe, text, muted, edge, hover, pressed, disabled, dim, accent, primary, primary_hover, ring = window_colors()
    window.setStyleSheet(f"""
        QDialog {{ background: {canvas}; color: {text}; }}
        QLabel, QCheckBox {{ color: {text}; }}
        QLabel[geoRole="muted"] {{ color: {muted}; }}
        QLabel[geoRole="heading"] {{ color: {accent}; font-weight: bold; }}
        QLabel[geoRole="format"] {{ color: {accent}; background: {field}; border: 1px solid {edge};
                                   border-radius: 4px; padding: 3px 8px; font-weight: bold; }}
        QCheckBox {{ spacing: 7px; }}
        QPushButton {{ background: {field}; color: {text}; border: 2px solid {edge};
                       border-radius: 4px; padding: 5px 11px; min-height: 22px; font-weight: bold; }}
        QPushButton:hover {{ background: {hover}; }}
        QPushButton:pressed, QPushButton:checked {{ background: {pressed}; }}
        QFrame#myGeoExportFormatSwitch {{
            background: {field}; border: 1px solid {edge}; border-radius: 4px;
        }}
        QFrame#myGeoExportFormatSwitch QPushButton[geoRole="formatChoice"] {{
            background: {field}; border: 0; border-bottom: 1px solid transparent;
            border-radius: 0; min-width: 26px; min-height: 14px; padding: 1px 2px; font-size: 12px;
        }}
        QFrame#myGeoExportFormatSwitch QPushButton#myGeoExportFormatMS {{
            border-right: 1px solid {edge};
            border-top-left-radius: 3px; border-bottom-left-radius: 3px;
        }}
        QFrame#myGeoExportFormatSwitch QPushButton#myGeoExportFormatKMZ {{
            border-top-right-radius: 3px; border-bottom-right-radius: 3px;
        }}
        QFrame#myGeoExportFormatSwitch QPushButton[geoRole="formatChoice"]:hover {{
            background: {hover};
        }}
        QFrame#myGeoExportFormatSwitch QPushButton[geoRole="formatChoice"]:checked {{
            background: {primary}; color: white;
        }}
        QFrame#myGeoExportFormatSwitch QPushButton[geoRole="formatChoice"]:focus {{
            border-bottom: 1px solid {ring};
        }}
        QPushButton[geoRole="primary"] {{ background: {primary}; color: white; border-color: {primary}; }}
        QPushButton[geoRole="primary"]:hover {{ background: {primary_hover}; }}
        QPushButton:focus, QPushButton[geoRole="primary"]:focus {{ border-color: {ring}; }}
        QPushButton:disabled, QPushButton[geoRole="primary"]:disabled {{
            background: {disabled}; color: {dim}; border-color: {edge};
        }}
        QTreeWidget, QPlainTextEdit {{ background: {panel}; color: {text};
            alternate-background-color: {stripe}; border: 1px solid {edge};
            selection-background-color: #435536; selection-color: white;
        }}
        QTreeWidget#guruLayerOptions {{
            alternate-background-color: {stripe}; border: 1px solid {edge}; border-radius: 5px;
        }}
        QTreeWidget#guruLayerOptions::item {{
            border: 0; border-bottom: 1px solid {field}; padding-left: 5px;
        }}
        QTreeWidget#guruLayerOptions QHeaderView::section {{
            border: 0; border-bottom: 1px solid {edge}; padding: 5px 7px;
        }}
        QTreeWidget#guruLayerOptions QSpinBox {{
            background: {field}; color: {text}; border: 1px solid transparent;
            border-radius: 4px; padding: 2px 4px; margin: 4px 10px;
        }}
        QTreeWidget#guruLayerOptions QSpinBox:focus {{
            background: {panel}; border-color: {ring};
        }}
        QTreeWidget#guruLayerOptions QToolButton {{
            background: transparent; border: 1px solid transparent; border-radius: 4px; padding: 4px;
        }}
        QTreeWidget#guruLayerOptions QToolButton:hover,
        QTreeWidget#guruLayerOptions QToolButton:checked {{
            background: {hover};
        }}
        QTreeWidget#guruLayerOptions QToolButton:focus {{
            border-color: {ring};
        }}
        QTreeWidget#guruLayerOptions QToolButton[geoRole="expression"] {{
            background: {field}; color: {text}; border: 2px solid {edge};
            border-radius: 4px; padding: 1px 9px; min-width: 21px; min-height: 21px;
            font-weight: bold;
        }}
        QTreeWidget#guruLayerOptions QToolButton[geoRole="expression"]:hover {{
            background: {hover};
        }}
        QTreeWidget#guruLayerOptions QToolButton[geoRole="expression"]:checked,
        QTreeWidget#guruLayerOptions QToolButton[geoRole="expression"]:pressed {{
            background: {pressed};
        }}
        QTreeWidget#guruLayerOptions QToolButton[geoRole="expression"]:focus {{
            border-color: {ring};
        }}
        QTreeWidget#guruLayerOptions QScrollBar {{
            background: {panel}; border: 0; margin: 0;
        }}
        QTreeWidget#guruLayerOptions QScrollBar:vertical {{ width: 10px; }}
        QTreeWidget#guruLayerOptions QScrollBar:horizontal {{ height: 10px; }}
        QTreeWidget#guruLayerOptions QScrollBar::handle {{
            background: {edge}; border-radius: 4px; min-height: 22px; min-width: 22px;
        }}
        QTreeWidget#guruLayerOptions QScrollBar::add-line,
        QTreeWidget#guruLayerOptions QScrollBar::sub-line {{
            width: 0; height: 0;
        }}
        QTreeWidget#guruLayerOptions QScrollBar::add-page,
        QTreeWidget#guruLayerOptions QScrollBar::sub-page {{
            background: transparent;
        }}
        QDialog#myGeoExportExpressionDialog QTabWidget::pane {{
            background: {panel}; border: 1px solid {edge}; border-radius: 4px;
        }}
        QDialog#myGeoExportExpressionDialog QTabBar::tab {{
            background: {field}; color: {text}; padding: 7px 12px; margin-right: 3px;
            border: 1px solid {edge}; border-top-left-radius: 4px; border-top-right-radius: 4px;
        }}
        QDialog#myGeoExportExpressionDialog QTabBar::tab:selected {{
            background: {panel}; color: {accent}; font-weight: bold;
        }}
        QDialog#myGeoExportExpressionDialog QLineEdit,
        QDialog#myGeoExportExpressionDialog QComboBox,
        QDialog#myGeoExportExpressionDialog QTextBrowser {{
            background: {panel}; color: {text}; border: 1px solid {edge};
            border-radius: 4px; padding: 4px 6px;
        }}
        QDialog#myGeoExportExpressionDialog QToolButton {{
            background: {field}; color: {text}; border: 1px solid {edge};
            border-radius: 4px; padding: 3px;
        }}
        QDialog#myGeoExportExpressionDialog QToolButton:hover {{ background: {hover}; }}
        QDialog#myGeoExportExpressionDialog QToolButton:disabled {{
            background: {panel}; color: {dim}; border-color: {field};
        }}
        QDialog#myGeoExportExpressionDialog QTreeView {{
            background: {panel}; color: {text}; border: 1px solid {edge}; border-radius: 4px;
        }}
        QDialog#myGeoExportExpressionDialog QTreeView::item {{
            background: {panel}; color: {text}; min-height: 21px;
        }}
        QDialog#myGeoExportExpressionDialog QTreeView::item:selected {{
            background: {primary}; color: white;
        }}
        QDialog#myGeoExportExpressionDialog QPushButton[geoRole="operator"] {{
            padding: 2px; font-weight: normal; min-height: 20px;
        }}
        QDialog#myGeoExportExpressionDialog QsciScintilla {{
            border: 1px solid {edge}; border-radius: 4px;
        }}
        QPlainTextEdit {{ padding: 5px; }}
        QHeaderView {{ background: {field}; }}
        QHeaderView::section {{ background: {field}; color: {text}; border: 0;
            border-bottom: 1px solid {edge}; border-right: 1px solid {edge};
            padding: 6px; font-weight: bold;
        }}
        QSpinBox {{ background: {field}; color: {text}; border: 1px solid {edge};
            border-radius: 3px; padding: 2px 4px; min-height: 19px;
            selection-background-color: #435536; selection-color: white;
        }}
        QSpinBox:focus {{ border-color: {ring}; }}
        QProgressBar {{ background: {field}; color: {text}; border: 1px solid {edge};
                        border-radius: 3px; text-align: center; }}
        QProgressBar::chunk {{ background: {primary}; border-radius: 3px; }}
    """)

    if window.objectName() == "myGeoExportExpressionDialog":
        palette = window.palette()
        for role, color in ((QPalette.ColorRole.Window, canvas), (QPalette.ColorRole.Base, panel),
                            (QPalette.ColorRole.AlternateBase, stripe), (QPalette.ColorRole.Text, text),
                            (QPalette.ColorRole.WindowText, text), (QPalette.ColorRole.ButtonText, text),
                            (QPalette.ColorRole.Button, field), (QPalette.ColorRole.Highlight, primary),
                            (QPalette.ColorRole.HighlightedText, "#ffffff")):
            palette.setColor(role, QColor(color))
        window.setPalette(palette)
        for editor in window.findChildren(QsciScintilla):
            lexer = editor.lexer()
            editor.setPaper(QColor(panel))
            editor.setColor(QColor(text))
            if lexer is not None:
                lexer.setDefaultPaper(QColor(panel))
                lexer.setDefaultColor(QColor(text))
                for index in range(128):
                    if not lexer.description(index):
                        continue
                    ink = lexer.color(index)
                    if not ink.isValid() or (dark and ink.lightness() < 145):
                        ink = QColor(text) if not ink.isValid() or ink.saturation() < 25 else QColor.fromHsl(
                            ink.hue(), min(ink.saturation(), 155), 180)
                    lexer.setPaper(QColor(panel), index)
                    lexer.setColor(ink, index)
            editor.setCaretForegroundColor(QColor(text))
            editor.setCaretLineBackgroundColor(QColor(stripe))
            editor.setMarginsBackgroundColor(QColor(field))
            editor.setMarginsForegroundColor(QColor(muted))
            editor.setSelectionBackgroundColor(QColor(primary))
            editor.setSelectionForegroundColor(QColor("#ffffff"))

def tx(en, uk):
    language = QgsApplication.locale().strip().replace("-", "_").partition("_")[0].casefold()
    return uk if language == "uk" else en


STYLE_WARNINGS_UK = {
    "Map-unit sizes were converted at the current QGIS scale.": "Розміри в одиницях карти перераховано за поточним масштабом QGIS.",
    "Long dash patterns were shortened to fit the MS format.": "Довгі штрихи скорочено відповідно до обмежень формату MS.",
    "Custom dash phase offsets are not transferred.": "Початковий зсув штрихів не перенесено.",
    "An unsupported dash pattern was exported as a solid stroke.": "Цей тип штрихування не підтримується. Лінію експортовано суцільною.",
    "A point symbol could not be rendered; a generic marker was substituted.": "Не вдалося відтворити символ точки. Використано стандартну позначку.",
    "Data-defined symbol overrides were approximated by their base symbol.": "Замість стилю, заданого атрибутами, використано базовий символ.",
    "A data-defined value could not be evaluated; the default was used.": "Не вдалося обчислити значення з атрибутів. Використано значення за замовчуванням.",
    "Some data-defined symbol settings could not be transferred.": "Деякі параметри символу, задані атрибутами, не перенесено.",
    "Some data-defined label settings could not be transferred.": "Деякі параметри підписів, задані атрибутами, не перенесено.",
    "Advanced layers of the line symbol could not be transferred.": "Деякі складні складові символу лінії не перенесено.",
    "Suggested line label anchors are fixed at export; automatic repositioning may differ.": "Рекомендовані точки прив’язки підписів фіксуються під час експорту. Автоматичне зміщення може відрізнятися.",
    "A line label anchor could not be exported; automatic placement was used.": "Не вдалося перенести точку прив’язки підпису вздовж лінії. Використано автоматичне розміщення.",
    "Labels at the same position were combined using the first label style.": "Підписи в одній точці об’єднано зі стилем першого підпису.",
    "A pinned label could not be positioned; automatic placement was used.": "Не вдалося перенести позицію підпису. Використано автоматичне розміщення.",
    "An advanced line symbol was approximated with a solid line.": "Складний стиль лінії замінено суцільною лінією.",
    "A stacked stroke was simplified.": "Кілька штрихів контуру спрощено до одного.",
    "A multi-layer line symbol was simplified.": "Багатошаровий стиль лінії спрощено.",
    "A complex polygon fill was approximated with a flat colour.": "Складну заливку полігона замінено одноколірною.",
    "Polygon patterns or stacked fills were simplified.": "Візерунки або багатошарову заливку полігонів спрощено.",
    "A dashed polygon outline was simplified to a solid outline.": "Штриховий контур полігона замінено суцільним.",
    "Rule-based or advanced labels are not exported.": "Підписи за правилами або зі складними налаштуваннями не перенесено.",
    "An unsupported polygon brush was exported as a flat fill.": "Непідтримувану заливку полігона замінено одноколірною.",
    "The label position expression could not be prepared.": "Не вдалося підготувати вираз позиції підпису.",
    "Only point geometry generators are supported for exported label positions.": "Для позицій підписів підтримуються лише генератори точок.",
    "The label position expression did not return one valid point; default placement was used.": "Вираз не повернув одну дійсну точку. Використано стандартну позицію підпису.",
    "KMZ uses solid lines for dashed strokes.": "У KMZ штрихові лінії замінено суцільними.",
    "KMZ uses a flat translucent fill for patterned areas.": "У KMZ візерунки замінено рівномірною напівпрозорою заливкою.",
    "Some line marker placements or offsets were not transferred.": "Деякі позиції або зсуви маркерів лінії не перенесено.",
    "Rotation of endpoint markers along the line was not transferred.": "Поворот кінцевих маркерів уздовж лінії не перенесено.",
    "A polygon pattern could not be rendered and was omitted.": "Не вдалося відтворити візерунок полігона. Його пропущено.",
    "A large polygon pattern tile was reduced for export.": "Великий візерунок полігона зменшено для експорту.",
    "An unsupported polygon brush was omitted instead of flattened.": "Непідтримувану заливку пропущено, а не замінено суцільною.",
    "A polygon pattern layer was omitted because its repeat does not fit the combined tile.": "Шар візерунка пропущено: його період завеликий для об’єднаної заливки.",
    "Unsupported polygon symbol layers were omitted rather than replaced with solid fill.": "Непідтримувані шари символу пропущено, а не замінено суцільною заливкою.",
    "One or more advanced polygon symbol layers were not transferred.": "Деякі складні шари символу полігона не перенесено.",
    "This labeling type is not supported.": "Цей тип підписів не підтримується.",
    "A label rule could not be evaluated.": "Не вдалося обчислити умову правила підпису.",
    "Multiple matching labels were reduced to the first nonempty label.": "Якщо підходить кілька підписів, використано перший непорожній.",
    "Data-defined label settings were simplified.": "Налаштування підписів, задані атрибутами, спрощено.",
    "A label expression could not be prepared.": "Не вдалося обробити вираз підпису.",
    "This renderer is not supported; a generic symbol was used.": "Цей спосіб оформлення не підтримується. Використано стандартний символ.",
    "Some features were exported using styles outside the current QGIS scale.": "Для деяких об’єктів використано стиль, доступний поза поточним масштабом QGIS.",
    "Features with multiple matching rules use the topmost symbol.": "Якщо підходить кілька правил, використано верхній символ.",
    "The custom label could not be evaluated; the QGIS label was used.": "Не вдалося обчислити власний підпис. Використано підпис QGIS.",
    "The custom description could not be evaluated; default details were used.": "Не вдалося обчислити власний опис. Використано стандартний опис.",
    "One or more labels could not be evaluated.": "Не вдалося обчислити деякі підписи.",
}


PARAMETER_NAMES_UK = {
    "Font size": "розмір шрифту", "Font size unit": "одиниця розміру шрифту",
    "Text color": "колір тексту", "Color": "колір", "Opacity": "непрозорість",
    "Stroke width": "товщина контуру", "Stroke color": "колір контуру",
    "Fill color": "колір заливки", "Show label": "видимість підпису",
    "Rotation": "поворот", "Label rotation": "поворот підпису",
    "Position (X)": "позиція X", "Position (Y)": "позиція Y",
    "Horizontal alignment": "горизонтальне вирівнювання",
    "Vertical alignment": "вертикальне вирівнювання",
}


def warning_text(warning):
    for prefix, caption in (
        ("Used the default for: ", "Використано значення за замовчуванням для: "),
        ("Label parameters not transferred: ", "Не перенесено параметри підписів: "),
        ("Symbol parameters not transferred: ", "Не перенесено параметри символу: "),
    ):
        if warning.startswith(prefix):
            names = "; ".join(PARAMETER_NAMES_UK.get(name, name) for name in warning[len(prefix):].split("; "))
            return tx(warning, caption + names + ".")
    return tx(warning, STYLE_WARNINGS_UK.get(warning, warning))


def geometry_name(kind):
    return {
        Qgis.GeometryType.Point: tx("Points", "Точки"),
        Qgis.GeometryType.Line: tx("Lines", "Лінії"),
        Qgis.GeometryType.Polygon: tx("Polygons", "Полігони"),
    }[kind]


def exportable(layer):
    return (isinstance(layer, QgsVectorLayer) and layer.isValid()
            and layer.geometryType() in (Qgis.GeometryType.Point,
                                         Qgis.GeometryType.Line,
                                         Qgis.GeometryType.Polygon))


def button_value(button):
    return button.value if hasattr(button, "value") else int(button)


class LabelCell(QCheckBox):
    """A centered checkbox with a clickable target spanning its cell."""
    def sizeHint(self):
        return QSize(34, 37)

    def hitButton(self, position):
        return self.rect().contains(position)

    def paintEvent(self, _event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            center = self.rect().center()
            box = QRectF(center.x() - 9, center.y() - 9, 18, 18)
            dark = QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
            painter.setPen(QPen(QColor("#e4c777" if self.hasFocus() else "#7c8570"), 1.3))
            painter.setBrush(QColor("#4b5b34" if self.isChecked() else
                                    ("#30362b" if dark else "#edf0e5")))
            painter.drawRoundedRect(box, 4, 4)
            if self.isChecked():
                painter.setPen(QPen(QColor("#ffffff"), 2, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.drawPolyline(QPolygonF([QPointF(box.x() + 4, box.y() + 9),
                                                QPointF(box.x() + 8, box.y() + 12),
                                                QPointF(box.x() + 14, box.y() + 6)]))
        finally:
            painter.end()


class SignedSpinBox(QSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def textFromValue(self, value):
        text = super().textFromValue(value)
        return self.locale().positiveSign() + text if value > 0 else text


def layer_text_key(layer):
    return f"MyGeoExport/layerText/{layer.id()}"


def default_expression(layer, index):
    if index == 0:
        labeling = layer.labeling()
        if layer.labelsEnabled() and labeling is not None and labeling.type() == "simple":
            definition = labeling.settings()
            if definition.fieldName.strip():
                return (definition.fieldName if definition.isExpression else
                        QgsExpression.quotedColumnRef(definition.fieldName))
        name = next((field.name() for field in layer.fields() if field.name().casefold() == "name"), "")
        return (f"coalesce(nullif(trim(to_string({QgsExpression.quotedColumnRef(name)})), ''), @layer_name)"
                if name else "@layer_name")
    rows = []
    for name, title in description_fields(layer):
        field = QgsExpression.quotedColumnRef(name)
        value = f"nullif(trim(to_string({field})), '')"
        rows.append(f"    {QgsExpression.quotedString(title + ': ')} || {value}")
    if not rows:
        return "''"
    return ("array_to_string(\n  array_filter(array(\n" + ",\n".join(rows) +
            "\n  ), @element IS NOT NULL),\n  char(10)\n)")


class MapLabelCheckBox(QCheckBox):
    indicator_size = 18
    gap = 10

    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        font = self.font()
        font.setBold(True)
        self.setFont(font)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def sizeHint(self):
        metrics = self.fontMetrics()
        return QSize(metrics.horizontalAdvance(self.text()) + self.indicator_size + self.gap + 28,
                     max(42, metrics.height() + 14))

    def minimumSizeHint(self):
        return self.sizeHint()

    def content_rect(self):
        width = self.fontMetrics().horizontalAdvance(self.text()) + self.indicator_size + self.gap
        return QRectF((self.width() - width) / 2, 0, width, self.height())

    def hitButton(self, position):
        return self.rect().contains(position)

    def paintEvent(self, _event):
        (_, _, field, _, ink, _, edge, hover, pressed, disabled, dim,
         accent, primary, _, ring) = window_colors()
        checked = self.isChecked()
        fill = (disabled if not self.isEnabled() else pressed if checked or self.isDown()
                else hover if self.underMouse() else field)
        border = ring if self.hasFocus() else accent if checked and self.isEnabled() else edge
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(border), 2))
            painter.setBrush(QColor(fill))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 5, 5)
            content = self.content_rect()
            side = self.indicator_size
            if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
                box_x = content.right() - side
                text_rect = content.adjusted(0, 0, -side - self.gap, 0)
            else:
                box_x = content.left()
                text_rect = content.adjusted(side + self.gap, 0, 0, 0)
            box = QRectF(box_x, (self.height() - side) / 2, side, side)
            painter.setPen(QPen(QColor(border), 1.3))
            painter.setBrush(QColor(primary if checked else field))
            painter.drawRoundedRect(box, 4, 4)
            if checked:
                painter.setPen(QPen(QColor("#ffffff"), 2, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.drawPolyline(QPolygonF([QPointF(box.x() + 4, box.y() + 9),
                                               QPointF(box.x() + 8, box.y() + 12),
                                               QPointF(box.x() + 14, box.y() + 6)]))
            painter.setPen(QColor(dim if not self.isEnabled() else accent if checked else ink))
            painter.setFont(self.font())
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, self.text())
        finally:
            painter.end()


class LayerExpressionDialog(QgsExpressionBuilderDialog):
    def __init__(self, layer, expression, default, title, parent=None, show_on_map=None):
        super().__init__(layer, expression or default, parent)
        self.setObjectName("myGeoExportExpressionDialog")
        self.default = default
        self.setWindowTitle(title + " · " + layer.name())
        self.map_checkbox = None
        layout = self.layout()
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        buttons = self.findChild(QDialogButtonBox)
        self.default_button = None
        if show_on_map is not None:
            footer = QWidget(self)
            footer_layout = QHBoxLayout(footer)
            footer_layout.setContentsMargins(0, 0, 0, 0)
            footer_layout.setSpacing(8)
            self.default_button = QPushButton(tx("Use default", "Використати стандартний"), footer)
            self.default_button.setAutoDefault(False)
            footer_layout.addWidget(self.default_button)
            self.map_checkbox = MapLabelCheckBox(
                tx("Show label on the map", "Показувати підпис на карті"), footer)
            self.map_checkbox.setObjectName("myGeoExportMapLabel")
            self.map_checkbox.setChecked(show_on_map)
            footer_layout.addWidget(self.map_checkbox, 1)
            if buttons is not None and layout.replaceWidget(buttons, footer) is not None:
                footer_layout.addWidget(buttons)
            elif isinstance(layout, QGridLayout):
                layout.addWidget(footer, layout.rowCount(), 0, 1, layout.columnCount())
            else:
                layout.addWidget(footer)
        elif buttons:
            self.default_button = buttons.addButton(tx("Use default", "Використати стандартний"),
                                                    QDialogButtonBox.ButtonRole.ResetRole)
        if self.default_button:
            self.default_button.clicked.connect(self.use_default)
        if buttons:
            accept = buttons.button(QDialogButtonBox.StandardButton.Ok)
            if accept:
                accept.setProperty("geoRole", "primary")
        operators = {"=", "+", "-", "/", "*", "^", "||", "(", ")", "'\\n'"}
        for button in self.findChildren(QPushButton):
            if button.text() in operators:
                button.setProperty("geoRole", "operator")
        splitter = self.findChild(QSplitter, "splitter")
        if splitter and splitter.count() == 2:
            splitter.setSizes([440, 560])
        elif splitter and splitter.count() == 3:
            splitter.setSizes([440, 300, 230])
        style_window(self)

    def use_default(self):
        self.setExpressionText(self.default)

    def value(self):
        value = self.expressionText().strip()
        return "" if value == self.default.strip() else value


class LayerOptionsHeader(QHeaderView):
    scale_columns = (3, 4)
    column_weights = (9, 38, 15, 10, 10, 9, 9)

    def __init__(self, parent):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setSectionsMovable(False)
        self.minimum_widths = ()

    def set_proportions(self, minimum_widths):
        self.minimum_widths = tuple(minimum_widths)
        self.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.setStretchLastSection(False)
        self.fit_columns()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_columns()

    def fit_columns(self):
        if len(self.minimum_widths) != self.count() or not self.minimum_widths:
            return
        remaining = max(self.viewport().width(), sum(self.minimum_widths))
        pending = list(range(self.count()))
        widths = list(self.minimum_widths)
        # Give space to dense headers/controls first, then split the remaining
        # width proportionally. Below the minimum width, keep horizontal scrolling.
        while pending:
            weight = sum(self.column_weights[col] for col in pending)
            clamped = [col for col in pending
                       if remaining * self.column_weights[col] < widths[col] * weight]
            if not clamped:
                for col in pending[:-1]:
                    widths[col] = remaining * self.column_weights[col] // weight
                widths[pending[-1]] = remaining - sum(widths[col] for col in pending[:-1])
                break
            for col in clamped:
                remaining -= widths[col]
                pending.remove(col)
        for column, width in enumerate(widths):
            if self.sectionSize(column) != width:
                self.resizeSection(column, width)

    def band_height(self):
        return super().sizeHint().height()

    def sizeHint(self):
        size = super().sizeHint()
        size.setHeight(size.height() + self.band_height())
        return size

    def paintSection(self, painter, rect, index):
        if index in self.scale_columns:
            rect = rect.adjusted(0, self.band_height(), 0, 0)
        super().paintSection(painter, rect, index)

    def scale_group_rect(self):
        columns = [col for col in self.scale_columns if not self.isSectionHidden(col)]
        if not columns:
            return QRect()
        left = min(self.sectionViewportPosition(col) for col in columns)
        right = max(self.sectionViewportPosition(col) + self.sectionSize(col) for col in columns)
        return QRect(left, 0, right - left, self.band_height())

    def paintEvent(self, event):
        super().paintEvent(event)
        span = self.scale_group_rect()
        if not span.intersects(event.rect()):
            return
        option = QStyleOptionHeader()
        self.initStyleOption(option)
        option.rect = span
        option.text = tx("Scale, %", "Масштаб, %")
        option.textAlignment = Qt.AlignmentFlag.AlignCenter
        painter = QPainter(self.viewport())
        painter.setClipRegion(event.region())
        self.style().drawControl(QStyle.ControlElement.CE_Header, option, painter, self)
        painter.end()


def expression_button_icon():
    source = QgsApplication.getThemeIcon("/mIconExpression.svg")
    dark = QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
    ink = QColor("#eef0e5" if dark else "#24291f")
    icon = QIcon()
    for scale in (1, 2):
        pixmap = source.pixmap(18 * scale, 18 * scale)
        if pixmap.isNull():
            continue
        painter = QPainter(pixmap)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(pixmap.rect(), ink)
        painter.end()
        pixmap.setDevicePixelRatio(scale)
        icon.addPixmap(pixmap)
    return icon


class LayerOptions(QTreeWidget):
    activationChanged = pyqtSignal()

    def __init__(self, layers, parent, pick=False, current=None):
        super().__init__(parent)
        self.setObjectName("guruLayerOptions")
        table_font = QFont("Segoe UI") if sys.platform == "win32" else QFontDatabase.systemFont(
            QFontDatabase.SystemFont.GeneralFont)
        table_font.setPointSize(11)
        self.setFont(table_font)
        self.setHeader(LayerOptionsHeader(self))
        self.header().setFont(table_font)
        self.layers = layers
        self.pick = pick
        settings = QgsSettings()
        self.map_labels = {layer.id(): False for layer in layers}
        self.text_rules = {
            layer.id(): tuple(settings.value(f"{layer_text_key(layer)}/{kind}", "", type=str)
                              for kind in ("label", "description")) for layer in layers}
        self.setRootIsDecorated(False)
        self.setIndentation(0)
        self.setAlternatingRowColors(True)
        self.setUniformRowHeights(True)
        self.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setHeaderLabels([tx("Export", "Експорт"), tx("Layer", "Шар"),
                              tx("Transparency, %", "Прозорість, %"),
                              tx("Symbols", "Символи"), tx("Text", "Текст"),
                              tx("Label", "Підпис"), tx("Description", "Опис")])
        self.header().setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        for column in range(self.columnCount()):
            self.headerItem().setTextAlignment(column, Qt.AlignmentFlag.AlignCenter)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in (0, 2, 3, 4, 5, 6):
            self.header().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        expression_icon = expression_button_icon()
        for layer in layers:
            row = QTreeWidgetItem(self, ["", layer.name()])
            row.setSizeHint(1, QSize(0, 37))
            row.setToolTip(1, f"{layer.name()} · {geometry_name(layer.geometryType())}")
            include = not pick or layer is current or (len(layers) == 1 and current not in layers)
            active = LabelCell(self)
            active.setObjectName("myGeoExportActiveCell")
            active.setAccessibleName(tx(f"Export layer: {layer.name()}", f"Експортувати шар: {layer.name()}"))
            active.setToolTip(tx("Include this layer in the export", "Включити цей шар до експорту"))
            active.setChecked(include)
            active.toggled.connect(self.activationChanged.emit)
            self.setItemWidget(row, 0, active)
            fields = (
                (2, tx("Extra transparency", "Додаткова прозорість"),
                 -100 - DEFAULT_TRANSPARENCY_CHANGE, 100 - DEFAULT_TRANSPARENCY_CHANGE, 1,
                 tx("0 keeps the export preset. Negative values make symbols more opaque; positive values make them more transparent.",
                    "0 зберігає стандартну прозорість експорту. Від’ємні значення зменшують прозорість, додатні збільшують.")),
                (3, tx("Symbol size", "Розмір символів"), -90, 200, 5, None),
                (4, tx("Text size", "Розмір тексту"), -90, 200, 5, None),
            )
            for column, title, low, high, step, hint in fields:
                number = SignedSpinBox(self)
                number.setFont(table_font)
                number.setRange(low, high)
                number.setSingleStep(step)
                number.setAccessibleName(f"{title}: {layer.name()}")
                number.setAccessibleDescription(tx("Change in percent", "Зміна у відсотках"))
                number.setToolTip(hint or tx(
                    "Positive values enlarge; negative values shrink. 0 keeps the default.",
                    "Додатне значення збільшує розмір, від’ємне зменшує. 0 залишає стандартний."))
                self.setItemWidget(row, column, number)
            for index, title in enumerate((tx("Label", "Підпис"), tx("Description", "Опис"))):
                cell = QWidget(self)
                layout = QHBoxLayout(cell)
                layout.setContentsMargins(0, 1, 0, 1)
                layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
                edit = QToolButton(cell)
                edit.setObjectName(("myGeoExportLabelExpression", "myGeoExportDescriptionExpression")[index])
                edit.setAccessibleName(title + ": " + layer.name())
                edit.setProperty("geoRole", "expression")
                if expression_icon.isNull():
                    edit.setText("ε")
                else:
                    edit.setIcon(expression_icon)
                    edit.setIconSize(QSize(18, 18))
                edit.setCheckable(True)
                self.refresh_expression_button(edit, layer, index)
                edit.clicked.connect(lambda _checked=False, lyr=layer, idx=index, caption=title, button=edit:
                                     self.edit_expression(lyr, idx, caption, button))
                layout.addWidget(edit)
                self.setItemWidget(row, 5 + index, cell)
        header = self.header()
        header_font = QFont(table_font)
        header_font.setBold(True)
        metrics = QFontMetrics(header_font)
        # Account for bold text and style padding even before the dialog style is installed.
        title_widths = [metrics.horizontalAdvance(self.headerItem().text(col)) + 26
                        for col in range(self.columnCount())]
        minimums = [max(width, self.sizeHintForColumn(col) + 4)
                    for col, width in enumerate(title_widths)]
        minimums[1] = max(135, title_widths[1])  # Long names elide instead of crowding controls.
        header.set_proportions(minimums)

    def refresh_expression_button(self, button, layer, index):
        expression = self.text_rules[layer.id()][index]
        visible_on_map = index == 0 and self.map_labels[layer.id()]
        button.setChecked(bool(expression) or visible_on_map)
        tooltip = expression or tx("Edit expression (automatic by default)",
                                   "Редагувати вираз (типово автоматично)")
        if index == 0:
            tooltip += "\n" + (tx("Label on map: on", "Підпис на карті: увімкнено") if visible_on_map else
                               tx("Label on map: off", "Підпис на карті: вимкнено"))
        button.setToolTip(tooltip)

    def edit_expression(self, layer, index, title, button):
        values = list(self.text_rules[layer.id()])
        dialog = LayerExpressionDialog(layer, values[index], default_expression(layer, index), title, self,
                                       show_on_map=self.map_labels[layer.id()] if index == 0 else None)
        if dialog.exec():
            values[index] = dialog.value()
            self.text_rules[layer.id()] = tuple(values)
            if index == 0:
                self.map_labels[layer.id()] = dialog.map_checkbox.isChecked()
        self.refresh_expression_button(button, layer, index)

    def chosen(self):
        return [layer for i, layer in enumerate(self.layers)
                if self.itemWidget(self.topLevelItem(i), 0).isChecked()]

    def values(self):
        result = {}
        for i, layer in enumerate(self.layers):
            row = self.topLevelItem(i)
            number = self.itemWidget(row, 2)
            number.interpretText()
            result[layer.id()] = (self.map_labels[layer.id()], DEFAULT_TRANSPARENCY_CHANGE + number.value())
        return result

    def scales(self):
        result = {}
        for i, layer in enumerate(self.layers):
            row = self.topLevelItem(i)
            symbol, text = (self.itemWidget(row, column) for column in (3, 4))
            symbol.interpretText()
            text.interpretText()
            result[layer.id()] = (symbol.value(), text.value())
        return result

    def set_all(self, state):
        previous = self.blockSignals(True)
        try:
            for i in range(self.topLevelItemCount()):
                self.itemWidget(self.topLevelItem(i), 0).setChecked(state == Qt.CheckState.Checked)
        finally:
            self.blockSignals(previous)


class NoticeDialog(QDialog):
    """A resizable result dialog, including selectable, scrollable details."""
    def __init__(self, parent, heading, hint, details, icon):
        super().__init__(parent)
        self.setWindowTitle(PLUGIN_NAME)
        self.setSizeGripEnabled(True)
        self.resize(500, 190)
        layout = QVBoxLayout(self)
        summary = QHBoxLayout()
        layout.addLayout(summary)
        icon_pixmap = {
            QMessageBox.Icon.Information: QStyle.StandardPixmap.SP_MessageBoxInformation,
            QMessageBox.Icon.Warning: QStyle.StandardPixmap.SP_MessageBoxWarning,
            QMessageBox.Icon.Question: QStyle.StandardPixmap.SP_MessageBoxQuestion,
        }.get(icon)
        if icon_pixmap is not None:
            badge = QLabel(self)
            badge.setPixmap(self.style().standardIcon(icon_pixmap).pixmap(32, 32))
            summary.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        body = QVBoxLayout()
        summary.addLayout(body, 1)
        self.heading = self.plain_label(heading)
        self.heading.setProperty("geoRole", "heading")
        font = self.heading.font()
        font.setBold(True)
        self.heading.setFont(font)
        self.hint = self.plain_label(hint)
        body.addWidget(self.heading)
        if hint:
            body.addWidget(self.hint)
        layout.addStretch()
        self.details = QPlainTextEdit(self)
        self.details.setReadOnly(True)
        self.details.setPlainText(details or "")
        self.details.setAccessibleName(tx("Export details", "Подробиці експорту"))
        self.details.hide()
        layout.addWidget(self.details, 1)
        self.buttons = QDialogButtonBox(self)
        self.setStandardButtons(QMessageBox.StandardButton.Ok)
        self.buttons.clicked.connect(self.button_clicked)
        if details:
            self.toggle = QPushButton(tx("Show details", "Показати подробиці"), self)
            self.toggle.setObjectName("guruDetailsToggle")
            self.toggle.setCheckable(True)
            self.toggle.setAutoDefault(False)
            self.toggle.toggled.connect(self.toggle_details)
            self.buttons.addButton(self.toggle, QDialogButtonBox.ButtonRole.ActionRole)
        layout.addWidget(self.buttons)
        style_window(self)

    def plain_label(self, text):
        label = QLabel(text, self)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setWordWrap(True)
        return label

    def toggle_details(self, expanded):
        self.details.setVisible(expanded)
        self.toggle.setText(tx("Hide details", "Приховати подробиці") if expanded
                            else tx("Show details", "Показати подробиці"))
        if expanded and self.height() < 315:
            self.resize(self.width(), 315)

    def setStandardButtons(self, buttons):
        self.buttons.setStandardButtons(QDialogButtonBox.StandardButton(button_value(buttons)))
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok:
            ok.setProperty("geoRole", "primary")
        for key, label in ((QDialogButtonBox.StandardButton.Yes, tx("Replace", "Замінити")),
                           (QDialogButtonBox.StandardButton.No, tx("Cancel", "Скасувати"))):
            button = self.buttons.button(key)
            if button:
                button.setText(label)

    def setDefaultButton(self, standard):
        button = self.buttons.button(QDialogButtonBox.StandardButton(button_value(standard)))
        if button:
            button.setDefault(True)
            button.setFocus()

    def button_clicked(self, button):
        standard = self.buttons.standardButton(button)
        if standard != QDialogButtonBox.StandardButton.NoButton:
            self.done(button_value(standard))

    def add_log_button(self, open_log):
        button = QPushButton(tx("Export log…", "Журнал експорту…"), self)
        button.setObjectName("myGeoExportOpenLog")
        button.setAutoDefault(False)
        button.clicked.connect(lambda: open_log(self))
        self.buttons.addButton(button, QDialogButtonBox.ButtonRole.ActionRole)

    def add_folder_button(self, folder):
        button = QPushButton(tx("Open folder", "Відкрити папку"), self)
        button.setObjectName("myGeoExportOpenFolder")
        button.setAutoDefault(False)

        def open_folder():
            if not folder.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder.absolute()))):
                notice(self, tx("Could not open the folder", "Не вдалося відкрити папку"),
                       str(folder), icon=QMessageBox.Icon.Warning).exec()

        button.clicked.connect(open_folder)
        self.buttons.addButton(button, QDialogButtonBox.ButtonRole.ActionRole)


def notice(parent, heading, hint="", details=None, icon=QMessageBox.Icon.Information):
    return NoticeDialog(parent, heading, hint, details, icon)


def result_notice(parent, output, count, skipped, warnings):
    reasons = {
        "no_geometry": tx("No geometry", "Без геометрії"),
        "filtered": tx("Hidden by the layer style", "Приховано стилем шару"),
        "invalid": tx("Invalid or unsupported geometry", "Некоректна або непідтримувана геометрія"),
    }
    details = [tx(f"Saved to: {output}", f"Збережено у: {output}")]
    details.extend(f"{reasons[key]}: {skipped[key]}" for key in reasons if skipped.get(key, 0))
    details.extend(f"{layer}: {warning_text(warning)}"
                   for layer, warning in warnings)
    incomplete = warnings or skipped.get("invalid", 0) or skipped.get("no_geometry", 0)
    hint = [tx(f"Exported features: {count}", f"Експортовано об’єктів: {count}")]
    if skipped.get("invalid", 0) or skipped.get("no_geometry", 0):
        hint.append(tx("Some objects could not be exported.", "Деякі об’єкти не вдалося експортувати."))
    if warnings:
        hint.append(tx("Some styles or labels differ from QGIS. See details.",
                       "Деякі стилі або підписи відрізняються. Див. подробиці."))
    box = notice(parent, tx(f"Saved {output.name}", f"Збережено «{output.name}»"),
                 "\n".join(hint), "\n".join(details),
                 QMessageBox.Icon.Warning if incomplete else QMessageBox.Icon.Information)
    box.add_folder_button(output.parent)
    return box


class MyGeoExport:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.log_action = None
        self.layer_view = None
        self.log_entries = deque(maxlen=1000)
        self.run_count = 0

    def initGui(self):
        icon = QIcon(str(Path(__file__).with_name("icon.svg")))
        self.action = QAction(icon,
                              tx("Export layers…", "Експортувати шари…"), self.iface.mainWindow())
        self.action.triggered.connect(self.run)
        self.iface.addPluginToMenu(PLUGIN_NAME, self.action)
        self.iface.addToolBarIcon(self.action)
        self.log_action = QAction(tx("Export log…", "Журнал експорту…"), self.iface.mainWindow())
        self.log_action.triggered.connect(lambda: self.show_log())
        self.iface.addPluginToMenu(PLUGIN_NAME, self.log_action)
        self.layer_view = self.iface.layerTreeView()
        self.layer_view.contextMenuAboutToShow.connect(self.add_layer_export)

    def unload(self):
        if self.layer_view is not None:
            self.layer_view.contextMenuAboutToShow.disconnect(self.add_layer_export)
            self.layer_view = None
        if self.action is not None:
            self.iface.removePluginMenu(PLUGIN_NAME, self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action.deleteLater()
            self.action = None
        if self.log_action is not None:
            self.iface.removePluginMenu(PLUGIN_NAME, self.log_action)
            self.log_action.deleteLater()
            self.log_action = None

    def log(self, message, level="info"):
        levels = {"info": Qgis.MessageLevel.Info, "warning": Qgis.MessageLevel.Warning,
                  "error": Qgis.MessageLevel.Critical}
        stamp = QDateTime.currentDateTime().toString("yyyy-MM-dd HH:mm:ss.zzz")
        self.log_entries.append(f"[{stamp}] {level.upper()}  {message}")
        QgsMessageLog.logMessage(message, PLUGIN_NAME, levels.get(level, Qgis.MessageLevel.Info), False)

    def log_exception(self, error):
        message = (error.strerror or "File system error") if isinstance(error, OSError) else str(error)
        # Keep source file contents, coordinates and raw attributes out of
        # diagnostics. Frame basenames and line numbers are enough to debug.
        stack = " → ".join(f"{Path(f.filename).name}:{f.lineno} ({f.name})"
                          for f in traceback.extract_tb(error.__traceback__)[-8:])
        self.log(f"{type(error).__name__}: {message}" + (f"\nTrace: {stack}" if stack else ""), "error")

    def show_log(self, parent=None):
        dialog = QDialog(parent or self.iface.mainWindow())
        dialog.setObjectName("myGeoExportLogDialog")
        dialog.setWindowTitle(tx("MyGeoExport · Export log", "MyGeoExport · Журнал експорту"))
        dialog.setSizeGripEnabled(True)
        dialog.resize(760, 430)
        layout = QVBoxLayout(dialog)
        log = QPlainTextEdit(dialog)
        log.setObjectName("myGeoExportLogText")
        log.setReadOnly(True)
        log.setPlainText("\n".join(self.log_entries) if self.log_entries else
                         tx("No exports in this session yet.", "У цьому сеансі ще не було експорту."))
        log.moveCursor(QTextCursor.MoveOperation.End)
        layout.addWidget(log, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(tx("Close", "Закрити"))
        buttons.rejected.connect(dialog.reject)
        copy = buttons.addButton(tx("Copy log", "Копіювати журнал"), QDialogButtonBox.ButtonRole.ActionRole)
        copy.setEnabled(bool(self.log_entries))
        copy.clicked.connect(lambda: QApplication.clipboard().setText("\n".join(self.log_entries)))
        layout.addWidget(buttons)
        style_window(dialog)
        dialog.exec()

    def add_layer_export(self, menu):
        selected_ids = {layer.id() for layer in self.layer_view.selectedLayers() if exportable(layer)}
        project = QgsProject.instance()
        # Keep the project's drawing order even when Ctrl-click order differs.
        ids = tuple(layer.id() for layer in project.layerTreeRoot().layerOrder()
                    if layer.id() in selected_ids)
        if not ids:
            return
        caption = (tx("Export layer…", "Експортувати шар…") if len(ids) == 1 else
                   tx(f"Export selected layers… ({len(ids)})",
                      f"Експортувати вибрані шари… ({len(ids)})"))
        action = QAction(self.action.icon(), caption, menu)
        action.setObjectName("guruExportLayerSelection")
        action.triggered.connect(lambda _checked=False: self.run_for_layers(ids))
        if menu.actions():
            menu.addSeparator()
        menu.addAction(action)

    def run_for_layers(self, layer_ids):
        project = QgsProject.instance()
        layers = [project.mapLayer(layer_id) for layer_id in layer_ids]
        if not layers or not all(exportable(layer) for layer in layers):
            notice(self.iface.mainWindow(), tx("Selected layers changed", "Вибір шарів змінився"),
                   tx("Select the layers again and reopen the export menu.",
                      "Виберіть шари ще раз і відкрийте меню експорту.")).exec()
            return
        self.choose_export_layers(layers, pick=False)

    def run(self):
        parent = self.iface.mainWindow()
        tree = QgsProject.instance().layerTreeRoot()
        layers = [layer for layer in tree.layerOrder() if exportable(layer)]
        if not layers:
            notice(parent, tx("No layers to export", "Немає шарів для експорту"),
                   tx("Add a point, line or polygon layer to the QGIS project.",
                      "Додайте до проєкту QGIS шар точок, ліній або полігонів.")).exec()
            return
        self.choose_export_layers(layers, pick=True)

    def choose_export_layers(self, layers, pick):
        dialog = QDialog(self.iface.mainWindow())
        dialog.setWindowTitle(PLUGIN_NAME)
        dialog.setSizeGripEnabled(True)
        dialog.resize(875, 370 if pick or len(layers) > 2 else 266)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        header = QHBoxLayout()
        title = QLabel(tx("Layer export", "Експорт шарів"))
        font = title.font()
        font.setPointSizeF(font.pointSizeF() + 2 if font.pointSizeF() > 0 else 13)
        title.setFont(font)
        title.setProperty("geoRole", "heading")
        header.addWidget(title)
        header.addStretch()
        formats = QFrame(dialog)
        formats.setObjectName("myGeoExportFormatSwitch")
        formats.setAccessibleName(tx("Export format", "Формат експорту"))
        format_row = QHBoxLayout(formats)
        format_row.setContentsMargins(1, 1, 1, 1)
        format_row.setSpacing(0)
        format_group = QButtonGroup(formats)
        format_group.setExclusive(True)
        for idx, suffix in enumerate((".ms", ".kmz")):
            option = QPushButton(suffix, formats)
            option.setObjectName("myGeoExportFormat" + suffix[1:].upper())
            option.setProperty("geoRole", "formatChoice")
            option.setAccessibleName(tx(f"Export format: {suffix}", f"Формат експорту: {suffix}"))
            option.setCheckable(True)
            option.setAutoDefault(False)
            policy = option.sizePolicy()
            policy.setVerticalPolicy(policy.Policy.Expanding)
            option.setSizePolicy(policy)
            format_group.addButton(option, idx)
            option.setChecked(idx == 0)
            format_row.addWidget(option, 1)
        header.addWidget(formats, alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)
        toolbar = QHBoxLayout()
        choose_all = QPushButton(tx("Select all", "Вибрати всі"), dialog)
        choose_all.setObjectName("guruSelectAll")
        clear_all = QPushButton(tx("Clear", "Зняти вибір"), dialog)
        clear_all.setObjectName("guruClearAll")
        if pick:
            toolbar.addWidget(choose_all)
            toolbar.addWidget(clear_all)
        else:
            choose_all.hide()
            clear_all.hide()
        toolbar.addStretch()
        count_label = QLabel()
        count_label.setObjectName("myGeoExportSelectionCount")
        count_label.setProperty("geoRole", "muted")
        toolbar.addWidget(count_label)
        layout.addLayout(toolbar)
        listing = LayerOptions(layers, dialog, pick=pick, current=self.iface.activeLayer())
        layout.addWidget(listing, 1)
        footer = QHBoxLayout()
        selection = self.feature_selection(footer)
        footer.addStretch()
        export = self.export_buttons(dialog, footer)
        layout.addLayout(footer)

        def update_buttons(*_):
            count = len(listing.chosen())
            count_label.setText(tx(f"Layers selected: {count}", f"Вибрано шарів: {count}"))
            export.setEnabled(count > 0)
            clear_all.setEnabled(count > 0)
            choose_all.setEnabled(count < len(layers))

        def set_all(state):
            listing.set_all(state)
            update_buttons()

        choose_all.clicked.connect(lambda: set_all(Qt.CheckState.Checked))
        clear_all.clicked.connect(lambda: set_all(Qt.CheckState.Unchecked))
        listing.activationChanged.connect(update_buttons)
        update_buttons()
        style_window(dialog)
        clear_all.ensurePolished()
        clear_size = clear_all.sizeHint()
        formats.setFixedSize(clear_size.width() + 12, clear_size.height() + 4)
        if not dialog.exec():
            return
        suffix = ".kmz" if format_group.checkedId() == 1 else ".ms"
        self.save_layers(listing.chosen(), selection.isChecked(), listing.values(), listing.scales(),
                         listing.text_rules, suffix=suffix)

    @staticmethod
    def feature_selection(layout):
        selection = QCheckBox(tx("Export selected features only", "Лише вибрані об’єкти"))
        layout.addWidget(selection)
        return selection

    @staticmethod
    def export_buttons(dialog, layout):
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        export = buttons.button(QDialogButtonBox.StandardButton.Ok)
        export.setText(tx("Export…", "Експортувати…"))
        export.setProperty("geoRole", "primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tx("Cancel", "Скасувати"))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return export

    def save_layers(self, choices, selected_only, layer_options, layer_scales=None, layer_text=None,
                    *, suffix=".ms"):
        parent = self.iface.mainWindow()
        title = PLUGIN_NAME
        if selected_only and not any(layer.selectedFeatureCount() for layer in choices):
            self.log("Export not started: no selected features in the chosen layers.", "warning")
            box = notice(parent, tx("No features selected", "Не вибрано жодного об’єкта"),
                   tx("Select features in QGIS or turn off “Export selected features only”.",
                      "Виберіть об’єкти в QGIS або вимкніть «Лише вибрані об’єкти»."))
            box.add_log_button(self.show_log)
            box.exec()
            return
        name = PLUGIN_NAME
        if len(choices) == 1:
            unsafe = '<>:"/\\|?*'
            layer_name = "".join("_" if c in unsafe or ord(c) < 32 else c
                                 for c in choices[0].name()).strip(" .")[:100]
            if layer_name:
                name += f" - {layer_name}"
        file_filter = (tx("Compressed KML (*.kmz)", "Стиснений KML (*.kmz)") if suffix == ".kmz"
                       else tx("Vector map (*.ms)", "Векторна карта (*.ms)"))
        filename, _ = QFileDialog.getSaveFileName(parent, title, str(Path.home() / name), file_filter)
        if not filename:
            self.log("Export not started: save dialog cancelled.")
            return
        output = Path(filename)
        if output.suffix.casefold() != suffix:
            output = output.with_suffix(suffix)
            if output.exists():
                replace = notice(parent, tx("Replace the existing file?", "Замінити наявний файл?"),
                                 output.name, icon=QMessageBox.Icon.Question)
                replace.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                replace.setDefaultButton(QMessageBox.StandardButton.No)
                if replace.exec() != button_value(QMessageBox.StandardButton.Yes):
                    self.log("Export not started: replacement was declined.")
                    return
        self.run_count += 1
        started = monotonic()
        self.log(f"Export #{self.run_count}: {output.name}; {len(choices)} layer(s); "
                 f"features: {'selected only' if selected_only else 'all visible'}; "
                 f"QGIS {Qgis.QGIS_VERSION}.")
        job = QProgressDialog(tx("Preparing the file…", "Підготовка файлу…"),
                              tx("Cancel", "Скасувати"), 0, 0, parent)
        job.setWindowTitle(title)
        job.setWindowModality(Qt.WindowModality.WindowModal)
        job.setMinimumDuration(0)
        job.setAutoClose(False)
        job.setAutoReset(False)
        style_window(job)
        job.show()

        def progress(done, total):
            if total:
                job.setMaximum(max(done, total))
                job.setValue(done)
            QApplication.processEvents()
            if job.wasCanceled():
                raise Cancelled
        error_notice = None
        try:
            count, skipped, warnings = export_layers(output, output.stem, choices,
                self.iface.mapCanvas().mapSettings(), selected_only, progress,
                layer_options=layer_options, trace=self.log, layer_scales=layer_scales, layer_text=layer_text)
        except Cancelled:
            self.log(f"Export cancelled after {monotonic() - started:.2f} s.")
            return
        except NoDrawableFeatures as error:
            self.log_exception(error)
            error_notice = notice(parent, tx("No features to export", "Немає об’єктів для експорту"),
                tx("Choose layers with visible points, lines or polygons and try again.",
                   "Виберіть шари з видимими точками, лініями або полігонами й повторіть спробу."))
        except MissingCRS as error:
            self.log_exception(error)
            error_notice = notice(parent, tx("Layer CRS not set", "Не задано систему координат шару"),
                tx(f"Set the correct CRS for “{error.layer_name}” in QGIS, then try again.",
                   f"Задайте правильну систему координат для шару «{error.layer_name}» й повторіть спробу."),
                icon=QMessageBox.Icon.Warning)
        except OSError as error:
            self.log_exception(error)
            error_notice = notice(parent, tx("Could not save the file", "Не вдалося зберегти файл"),
                tx("Choose a writable folder with enough space and try again.",
                   "Виберіть папку з правом запису та вільним місцем і повторіть спробу."),
                str(error), QMessageBox.Icon.Warning)
        except Exception as error:
            self.log_exception(error)
            error_notice = notice(parent, tx("Export failed", "Не вдалося експортувати"),
                tx("See details, then try exporting the layers one at a time.",
                   "Перегляньте подробиці й спробуйте експортувати шари по одному."),
                str(error), QMessageBox.Icon.Warning)
        finally:
            job.close()
        if error_notice is None:
            if layer_text is not None:
                settings = QgsSettings()
                for layer in choices:
                    for kind, value in zip(("label", "description"), layer_text.get(layer.id(), ("", ""))):
                        key = f"{layer_text_key(layer)}/{kind}"
                        if value:
                            settings.setValue(key, value)
                        else:
                            settings.remove(key)
            self.log(f"Export finished in {monotonic() - started:.2f} s; {count} feature(s); "
                     f"{sum(skipped.values())} skipped; {len(warnings)} warning(s).")
            error_notice = result_notice(parent, output, count, skipped, warnings)
        error_notice.add_log_button(self.show_log)
        error_notice.exec()
