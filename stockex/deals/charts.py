"""Native Excel bar charts (DrawingML) for the deal workbook.

Charts point at worksheet ranges, so they redraw when the model recalculates
(switching the case selector moves the bars). Cached values are embedded as
well, so a viewer that does not recalculate still shows the right picture.
Stacked bars with an invisible first series give the two charts a deal team
uses most: the football field (floating ranges) and the value-creation
waterfall.
"""

from dataclasses import dataclass, field
from xml.sax.saxutils import escape

C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"


@dataclass
class Series:
    name: str
    ref: str                     # e.g. "Charts!$D$6:$D$12"
    values: list                 # cached values, same length as the categories
    color: str | None = None     # hex RGB; None draws an invisible series
    labels: bool = False         # show value labels


@dataclass
class BarChart:
    title: str
    categories_ref: str
    categories: list
    series: list = field(default_factory=list)
    horizontal: bool = False
    number_format: str = "#,##0"
    anchor: tuple = (1, 1, 9, 20)   # zero-based (from col, from row, to col, to row)
    value_min: float | None = None  # fixed start of the value axis (floating bars read better off zero)


def _fill(color: str | None) -> str:
    if color is None:
        return "<c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>"
    return f'<c:spPr><a:solidFill><a:srgbClr val="{color}"/></a:solidFill><a:ln><a:noFill/></a:ln></c:spPr>'


def _text_cache(values: list) -> str:
    points = "".join(f'<c:pt idx="{i}"><c:v>{escape(str(v))}</c:v></c:pt>' for i, v in enumerate(values))
    return f'<c:strCache><c:ptCount val="{len(values)}"/>{points}</c:strCache>'


def _number_cache(values: list) -> str:
    points = "".join(f'<c:pt idx="{i}"><c:v>{float(v)!r}</c:v></c:pt>' for i, v in enumerate(values)
                     if isinstance(v, (int, float)) and not isinstance(v, bool))
    return f'<c:numCache><c:formatCode>General</c:formatCode><c:ptCount val="{len(values)}"/>{points}</c:numCache>'


def chart_xml(chart: BarChart) -> str:
    series = []
    for i, s in enumerate(chart.series):
        labels = ""
        if s.labels:
            labels = (f'<c:dLbls><c:numFmt formatCode="{escape(chart.number_format)}" sourceLinked="0"/>'
                      '<c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>'
                      '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="900" b="1"/></a:pPr>'
                      '<a:endParaRPr lang="en-US"/></a:p></c:txPr>'
                      '<c:showLegendKey val="0"/><c:showVal val="1"/><c:showCatName val="0"/>'
                      '<c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>')
        series.append(
            f'<c:ser><c:idx val="{i}"/><c:order val="{i}"/><c:tx><c:v>{escape(s.name)}</c:v></c:tx>'
            f'{_fill(s.color)}<c:invertIfNegative val="0"/>{labels}'
            f'<c:cat><c:strRef><c:f>{escape(chart.categories_ref)}</c:f>{_text_cache(chart.categories)}</c:strRef></c:cat>'
            f'<c:val><c:numRef><c:f>{escape(s.ref)}</c:f>{_number_cache(s.values)}</c:numRef></c:val></c:ser>')
    cat_axis_pos, val_axis_pos = ("l", "b") if chart.horizontal else ("b", "l")
    # Horizontal bars list categories top-down; the value axis then crosses at the bottom.
    cat_orientation = "maxMin" if chart.horizontal else "minMax"
    val_crosses = "max" if chart.horizontal else "autoZero"
    title = (f'<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="1200" b="1"/></a:pPr>'
             f'<a:r><a:rPr lang="en-US" sz="1200" b="1"/><a:t>{escape(chart.title)}</a:t></a:r></a:p></c:rich></c:tx>'
             '<c:overlay val="0"/></c:title>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<c:chartSpace xmlns:c="{C}" xmlns:a="{A}" xmlns:r="{R}"><c:roundedCorners val="0"/>'
        f'<c:chart>{title}<c:autoTitleDeleted val="0"/><c:plotArea><c:layout/>'
        f'<c:barChart><c:barDir val="{"bar" if chart.horizontal else "col"}"/><c:grouping val="stacked"/>'
        f'<c:varyColors val="0"/>{"".join(series)}<c:gapWidth val="55"/><c:overlap val="100"/>'
        '<c:axId val="50010"/><c:axId val="50020"/></c:barChart>'
        f'<c:catAx><c:axId val="50010"/><c:scaling><c:orientation val="{cat_orientation}"/></c:scaling>'
        f'<c:delete val="0"/><c:axPos val="{cat_axis_pos}"/><c:numFmt formatCode="General" sourceLinked="0"/>'
        '<c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="low"/>'
        '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="900"/></a:pPr><a:endParaRPr lang="en-US"/></a:p>'
        '</c:txPr><c:crossAx val="50020"/><c:crosses val="autoZero"/><c:auto val="1"/><c:lblAlgn val="ctr"/>'
        '<c:lblOffset val="100"/><c:noMultiLvlLbl val="0"/></c:catAx>'
        f'<c:valAx><c:axId val="50020"/><c:scaling><c:orientation val="minMax"/>'
        + ("" if chart.value_min is None else f'<c:min val="{chart.value_min!r}"/>')
        + '</c:scaling><c:delete val="0"/>'
        f'<c:axPos val="{val_axis_pos}"/><c:majorGridlines><c:spPr><a:ln w="6350"><a:solidFill>'
        '<a:srgbClr val="D9DEE7"/></a:solidFill></a:ln></c:spPr></c:majorGridlines>'
        f'<c:numFmt formatCode="{escape(chart.number_format)}" sourceLinked="0"/><c:majorTickMark val="out"/>'
        '<c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>'
        '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="900"/></a:pPr><a:endParaRPr lang="en-US"/></a:p>'
        f'</c:txPr><c:crossAx val="50010"/><c:crosses val="{val_crosses}"/><c:crossBetween val="between"/></c:valAx>'
        '</c:plotArea><c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart></c:chartSpace>')


def drawing_xml(charts: list) -> str:
    """One drawing part holding a graphic frame per chart; chart k links through relationship rId{k}."""
    anchors = []
    for k, chart in enumerate(charts, 1):
        c0, r0, c1, r1 = chart.anchor
        anchors.append(
            f'<xdr:twoCellAnchor editAs="oneCell"><xdr:from><xdr:col>{c0}</xdr:col><xdr:colOff>0</xdr:colOff>'
            f'<xdr:row>{r0}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from><xdr:to><xdr:col>{c1}</xdr:col>'
            f'<xdr:colOff>0</xdr:colOff><xdr:row>{r1}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to>'
            f'<xdr:graphicFrame macro=""><xdr:nvGraphicFramePr><xdr:cNvPr id="{k + 1}" name="Chart {k}"/>'
            '<xdr:cNvGraphicFramePr/></xdr:nvGraphicFramePr><xdr:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
            f'</xdr:xfrm><a:graphic><a:graphicData uri="{C}"><c:chart xmlns:c="{C}" xmlns:r="{R}" r:id="rId{k}"/>'
            '</a:graphicData></a:graphic></xdr:graphicFrame><xdr:clientData/></xdr:twoCellAnchor>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<xdr:wsDr xmlns:xdr="{XDR}" xmlns:a="{A}">{"".join(anchors)}</xdr:wsDr>')
