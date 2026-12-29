"""
Servicio oficial de generación de PDF y gestión de plantillas Word (.docx)
para el Soporte de Activación de Tarjeta Digital.
Unidad Administrativa Especial Junta Central de Contadores (UAE JCC).
"""

import os
import io
import re
import logging
import shutil
import subprocess
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from datetime import datetime, date, timezone, timedelta

COLOMBIA_TZ = timezone(timedelta(hours=-5))
from typing import Dict, Any, Optional, List, Tuple
from xml.sax.saxutils import escape as xml_escape

try:
    from lxml import etree as LXML_ET
except Exception:
    LXML_ET = None

logger = logging.getLogger("constancia_activacion_pdf")
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from reportlab.lib import colors
from reportlab.lib.utils import ImageReader
from reportlab.platypus import Paragraph
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_JUSTIFY, TA_LEFT, TA_CENTER, TA_RIGHT

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
WP_NS = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
PIC_NS = "{http://schemas.openxmlformats.org/drawingml/2006/picture}"
V_NS = "{urn:schemas-microsoft-com:vml}"

KEYWORDS_CONTADORES: List[Tuple[str, str]] = [
    ("TARJETA_PROFESIONAL", "Tarjeta profesional"),
    ("NOMBRE_COMPLETO", "Nombre completo"),
    ("EXPEDIENTE", "Expediente"),
    ("TIPO", "Tipo"),
    ("FECHA_EMISION", "Fecha emisión"),
    ("TIPO_IDENTIFICACION", "Tipo de identificación"),
    ("NUMERO_IDENTIFICACION", "Número de identificación"),
    ("CORREO", "Correo"),
    ("UNIVERSIDAD", "Universidad"),
    ("ESTADO_TARJETA", "Estado tarjeta"),
    ("ESTADO_REGISTRO", "Estado registro"),
    ("RESOLUCION", "Resolución"),
    ("FECHA_ESTADO", "Fecha del estado"),
    ("FECHA_RADICACION", "Fecha de radicación"),
    ("FECHA_RESOLUCION", "Fecha de resolución"),
    ("ACTA_JCC", "Acta JCC"),
    ("FECHA_GRADO", "Fecha de grado"),
    ("SECCIONAL", "Seccional"),
    ("FECHA_ACTIVACION", "Fecha activación"),
    ("NUMERO_SOPORTE", "Número de soporte (consecutivo por fecha de activación)"),
    ("FECHA_GENERACION", "Fecha y hora de generación del soporte"),
]

KEYWORDS_SOCIEDADES: List[Tuple[str, str]] = [
    ("EXPEDIENTE", "Expediente"),
    ("RAZON_SOCIAL", "Razón social"),
    ("NIT", "NIT"),
    ("TIPO", "Tipo"),
    ("CORREO", "Correo"),
    ("FECHA_EMISION", "Fecha emisión"),
    ("TIPO_REGISTRO", "Tipo de registro"),
    ("INSCRIPCION", "Inscripción"),
    ("FECHA_RADICACION", "Fecha de radicación"),
    ("ESTADO_TARJETA", "Estado de la tarjeta"),
    ("ESTADO_SOCIEDAD", "Estado de la sociedad"),
    ("RESOLUCION", "Resolución"),
    ("FECHA_RESOLUCION", "Fecha de resolución"),
    ("ACTA_JCC", "Acta JCC"),
    ("ESTADO_SOLICITUD", "Estado de la solicitud"),
    ("TIPO_SOLICITUD", "Tipo de solicitud"),
    ("FECHA_ACTIVACION", "Fecha activación"),
    ("NUMERO_SOPORTE", "Número de soporte (consecutivo por fecha de activación)"),
    ("FECHA_GENERACION", "Fecha y hora de generación del soporte"),
]

VALID_KEYS_CONTADORES = {k for k, _ in KEYWORDS_CONTADORES}
VALID_KEYS_SOCIEDADES = {k for k, _ in KEYWORDS_SOCIEDADES}

_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="jpg" ContentType="image/jpeg"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/><Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/><Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/><Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/></Types>"""

_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>"""

_STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial" w:eastAsia="Arial"/><w:sz w:val="20"/><w:szCs w:val="20"/><w:lang w:val="es-CO"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="80"/></w:pPr></w:pPrDefault></w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style></w:styles>"""

_HEADER1_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><w:p><w:pPr><w:jc w:val="right"/></w:pPr><w:r><w:drawing><wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="0" behindDoc="1" locked="0" layoutInCell="1" allowOverlap="1"><wp:simplePos x="0" y="0"/><wp:positionH relativeFrom="page"><wp:align>center</wp:align></wp:positionH><wp:positionV relativeFrom="page"><wp:align>center</wp:align></wp:positionV><wp:extent cx="4572000" cy="5913120"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/><wp:docPr id="2" name="Marca de agua"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr><pic:cNvPr id="2" name="watermark.jpg"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="rIdWm"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="4572000" cy="5913120"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:anchor></w:drawing></w:r><w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="2377440" cy="597408"/><wp:docPr id="1" name="Logo JCC"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr><pic:cNvPr id="1" name="logo.jpg"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="rIdLogo"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="2377440" cy="597408"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p></w:hdr>"""

_FOOTER1_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr><w:t xml:space="preserve">Síguenos en:</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="right" w:pos="9640"/></w:tabs><w:spacing w:before="0" w:after="0"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:color w:val="1A9BD7"/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">www.jcc.gov.co</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:color w:val="1A9BD7"/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr><w:t xml:space="preserve">#TuHistoriaNuestraHistoria</w:t></w:r></w:p></w:ftr>"""

_DOC_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rIdS" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/><Relationship Id="rIdH" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/><Relationship Id="rIdF" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/></Relationships>"""

_HDR_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rIdLogo" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/logo.jpg"/><Relationship Id="rIdWm" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/watermark.jpg"/></Relationships>"""

_DOCUMENT_CONTADORES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><w:body><w:p><w:pPr><w:spacing w:before="240" w:after="0"/><w:jc w:val="center"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr><w:t xml:space="preserve">UAE JUNTA CENTRAL DE CONTADORES</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="0" w:after="360"/><w:jc w:val="center"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr><w:t xml:space="preserve">SOPORTE DE ACTIVACIÓN DE LA TARJETA PROFESIONAL DIGITAL</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="2700"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">Número de Soporte:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">{NUMERO_SOPORTE}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="3500"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">Fecha y hora de generación:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">{FECHA_GENERACION}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="5600"/></w:tabs><w:spacing w:before="0" w:after="300"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">Identificador único de Registro (expediente):</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">{EXPEDIENTE}</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="0" w:after="100"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr><w:t xml:space="preserve">1. Identificación del titular</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Nombre completo:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">{NOMBRE_COMPLETO}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Tipo de identificación:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">{TIPO_IDENTIFICACION}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Número de identificación:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">{NUMERO_IDENTIFICACION}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Número de Tarjeta Profesional:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">{TARJETA_PROFESIONAL}</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="200" w:after="100"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr><w:t xml:space="preserve">2. Información de la Tarjeta Profesional Digital</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Fecha y hora de emisión:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">{FECHA_EMISION}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Fecha y hora de activación:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">{FECHA_ACTIVACION}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Canal de activación:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Aplicación móvil (JCC DIGITAL)</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="200" w:after="100"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr><w:t xml:space="preserve">3. Soporte de activación y entrega</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="0" w:after="200" w:line="300" w:lineRule="auto"/><w:jc w:val="both"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr><w:t xml:space="preserve">De acuerdo con los registros generados por la Consola de Administración de Tarjeta Profesional Digital de la UAE Junta Central De Contadores, el titular identificado en el presente documento completó satisfactoriamente el proceso de activación de su Tarjeta Profesional Digital en la fecha y hora señaladas en este soporte.</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="0" w:after="200" w:line="300" w:lineRule="auto"/><w:jc w:val="both"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr><w:t xml:space="preserve">En consecuencia, el presente documento deja soporte de la activación y puesta a disposición de la Tarjeta Profesional Digital a su titular y constituye el soporte electrónico de su entrega en el entorno digital.</w:t></w:r></w:p><w:sectPr><w:headerReference w:type="default" r:id="rIdH"/><w:footerReference w:type="default" r:id="rIdF"/><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="2300" w:right="1300" w:bottom="1700" w:left="1300" w:header="600" w:footer="700" w:gutter="0"/></w:sectPr></w:body></w:document>"""

_DOCUMENT_SOCIEDADES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><w:body><w:p><w:pPr><w:spacing w:before="240" w:after="0"/><w:jc w:val="center"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr><w:t xml:space="preserve">UAE JUNTA CENTRAL DE CONTADORES</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="0" w:after="360"/><w:jc w:val="center"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr><w:t xml:space="preserve">SOPORTE DE ACTIVACIÓN DE LA TARJETA PROFESIONAL DIGITAL</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="2700"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">Número de Soporte:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">{NUMERO_SOPORTE}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="3500"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">Fecha y hora de generación:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">{FECHA_GENERACION}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="5600"/></w:tabs><w:spacing w:before="0" w:after="300"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">Identificador único de Registro (expediente):</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr><w:t xml:space="preserve">{EXPEDIENTE}</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="0" w:after="100"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr><w:t xml:space="preserve">1. Identificación del titular</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Razón social:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">{RAZON_SOCIAL}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Tipo de identificación:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">NIT</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Número de identificación:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">{NIT}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Número de Tarjeta Profesional / Registro:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">{INSCRIPCION}</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="200" w:after="100"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr><w:t xml:space="preserve">2. Información de la Tarjeta Profesional Digital</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Fecha y hora de emisión:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">{FECHA_EMISION}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Fecha y hora de activación:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">{FECHA_ACTIVACION}</w:t></w:r></w:p><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="4400"/></w:tabs><w:spacing w:before="0" w:after="60"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Canal de activación:</w:t></w:r><w:r><w:tab/></w:r><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr><w:t xml:space="preserve">Aplicación móvil (JCC DIGITAL)</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="200" w:after="100"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr><w:t xml:space="preserve">3. Soporte de activación y entrega</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="0" w:after="200" w:line="300" w:lineRule="auto"/><w:jc w:val="both"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr><w:t xml:space="preserve">De acuerdo con los registros generados por la Consola de Administración de Tarjeta Profesional Digital de la UAE Junta Central De Contadores, el titular identificado en el presente documento completó satisfactoriamente el proceso de activación de su Tarjeta Profesional Digital en la fecha y hora señaladas en este soporte.</w:t></w:r></w:p><w:p><w:pPr><w:spacing w:before="0" w:after="200" w:line="300" w:lineRule="auto"/><w:jc w:val="both"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr><w:t xml:space="preserve">En consecuencia, el presente documento deja soporte de la activación y puesta a disposición de la Tarjeta Profesional Digital a su titular y constituye el soporte electrónico de su entrega en el entorno digital.</w:t></w:r></w:p><w:sectPr><w:headerReference w:type="default" r:id="rIdH"/><w:footerReference w:type="default" r:id="rIdF"/><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="2300" w:right="1300" w:bottom="1700" w:left="1300" w:header="600" w:footer="700" w:gutter="0"/></w:sectPr></w:body></w:document>"""


def extraer_palabras_clave_docx(docx_bytes: bytes) -> List[str]:
    """
    Extrae todas las palabras clave escritas entre llaves {PALABRA_CLAVE}
    dentro de word/document.xml, word/header*.xml y word/footer*.xml.
    Lanza ValueError si el archivo no es un .docx (ZIP + XML) válido.
    """
    if not docx_bytes:
        raise ValueError("El archivo está vacío.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(docx_bytes))
    except Exception as e:
        raise ValueError("El archivo seleccionado no es un documento Word (.docx) válido.") from e

    with zf:
        xml_names = [
            n for n in zf.namelist()
            if re.match(r"^word/(document|header\d*|footer\d*)\.xml$", n)
        ]
        if "word/document.xml" not in xml_names:
            raise ValueError("El archivo seleccionado no contiene una estructura Word (.docx) válida.")

        found: List[str] = []
        seen = set()
        pattern = re.compile(r"\{\s*([A-Za-z0-9_ÁÉÍÓÚÑáéíóúñ]+)\s*\}")
        for name in xml_names:
            try:
                tree = ET.fromstring(zf.read(name))
            except Exception as e_xml:
                raise ValueError("El contenido XML del documento Word (.docx) es inválido.") from e_xml

            for p in tree.iter(f"{W_NS}p"):
                text = "".join(t.text for t in p.iter(f"{W_NS}t") if t.text)
                for m in pattern.finditer(text):
                    key = m.group(1).strip()
                    if key and key not in seen:
                        seen.add(key)
                        found.append(key)
        return found


def validar_palabras_clave_docx(docx_bytes: bytes, tipo_tarjeta: str) -> Tuple[List[str], List[str]]:
    """
    Retorna (palabras_encontradas, palabras_invalidas) según el tipo ('contadores' o 'sociedades').
    """
    encontradas = extraer_palabras_clave_docx(docx_bytes)
    is_soc = "sociedad" in str(tipo_tarjeta or "").lower()
    valid_set = VALID_KEYS_SOCIEDADES if is_soc else VALID_KEYS_CONTADORES
    invalidas = [k for k in encontradas if k not in valid_set]
    return encontradas, invalidas


class ConstanciaActivacionPdfService:

    def __init__(self):
        self.assets_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "assets"
        )
        self.logo_path = os.path.join(self.assets_dir, "logo_certificado_jcc.jpg")
        self.watermark_path = os.path.join(self.assets_dir, "watermark_certificado_jcc.jpg")
        self.plantilla_contadores_path = os.path.join(self.assets_dir, "plantilla_activacion_contadores.docx")
        self.plantilla_sociedades_path = os.path.join(self.assets_dir, "plantilla_activacion_sociedades.docx")

    def generar_docx_ejemplo(self, tipo_tarjeta: str = "contadores") -> Tuple[bytes, str]:
        """
        Retorna el archivo Word (.docx) oficial de plantilla inicial con las palabras clave
        ubicadas, el logotipo institucional y la marca de agua oficial.
        """
        is_soc = "sociedad" in str(tipo_tarjeta or "").lower()
        filename = (
            "Formato_ejemplo_Plantilla_Activacion_Sociedades.docx"
            if is_soc else
            "Formato_ejemplo_Plantilla_Activacion_Contadores.docx"
        )
        asset_path = self.plantilla_sociedades_path if is_soc else self.plantilla_contadores_path
        if os.path.exists(asset_path):
            with open(asset_path, "rb") as f_docx:
                return f_docx.read(), filename
        titulo_core = (
            "Formato de ejemplo – Plantilla de activación (sociedad)"
            if is_soc else
            "Formato de ejemplo – Plantilla de activación (contador)"
        )
        core_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f"<dc:title>{titulo_core}</dc:title>"
            '<dcterms:created xsi:type="dcterms:W3CDTF">2026-11-18T12:00:00Z</dcterms:created>'
            "</cp:coreProperties>"
        )

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
            zf.writestr("_rels/.rels", _RELS_XML)
            zf.writestr(
                "word/document.xml",
                _DOCUMENT_SOCIEDADES_XML if is_soc else _DOCUMENT_CONTADORES_XML,
            )
            zf.writestr("word/styles.xml", _STYLES_XML)
            zf.writestr("word/header1.xml", _HEADER1_XML)
            zf.writestr("word/footer1.xml", _FOOTER1_XML)
            zf.writestr("word/_rels/document.xml.rels", _DOC_RELS_XML)
            zf.writestr("word/_rels/header1.xml.rels", _HDR_RELS_XML)
            zf.writestr("docProps/core.xml", core_xml)
            if os.path.exists(self.logo_path):
                zf.write(self.logo_path, "word/media/logo.jpg")
            if os.path.exists(self.watermark_path):
                zf.write(self.watermark_path, "word/media/watermark.jpg")
        buf.seek(0)
        return buf.getvalue(), filename

    @staticmethod
    def _format_datetime(dt_val: Any, empty_default: str = "No registrada") -> str:
        """Formatea fecha y hora a DD/MM/AAAA – HH:MM:SS."""
        if dt_val is None or str(dt_val).strip() == "":
            return empty_default
        if isinstance(dt_val, (datetime, date)):
            if isinstance(dt_val, datetime):
                return dt_val.strftime("%d/%m/%Y – %H:%M:%S")
            return dt_val.strftime("%d/%m/%Y – 00:00:00")

        s = str(dt_val).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y"):
            try:
                dt = datetime.strptime(s.split(".")[0], fmt)
                if ":" in s:
                    return dt.strftime("%d/%m/%Y – %H:%M:%S")
                return dt.strftime("%d/%m/%Y – 00:00:00")
            except Exception:
                continue
        return s

    @staticmethod
    def _format_tipo_identificacion(raw_val: Any) -> str:
        """Normaliza el código/texto de tipo de identificación a su nombre legible."""
        td = str(raw_val or "CC").strip().upper()
        if "EXTRANJER" in td or td in ("CE", "C.E."):
            return "Cédula de extranjería"
        if td == "PPT" or "PPT" in td:
            return "PPT"
        if "PASAPORTE" in td or td == "PA":
            return "Pasaporte"
        if "NIT" in td:
            return "NIT"
        if not td or "CC" in td or "CEDULA" in td or "CÉDULA" in td:
            return "Cédula de ciudadanía"
        return str(raw_val).strip()

    @classmethod
    def construir_mapa_reemplazo(cls, datos: Dict[str, Any], tipo_tarjeta: str = "contadores") -> Dict[str, str]:
        """
        Construye el diccionario de reemplazo {PALABRA_CLAVE: valor} para un registro
        de contador o sociedad. Si un campo no tiene valor, retorna cadena vacía "".
        """
        is_soc = "sociedad" in str(tipo_tarjeta or datos.get("tipo_tarjeta") or "").lower()

        def clean_val(v: Any) -> str:
            if v is None:
                return ""
            s = str(v).strip()
            return "" if s.lower() == "none" else s

        def clean_date(v: Any) -> str:
            if v is None or str(v).strip() == "":
                return ""
            return cls._format_datetime(v, empty_default="")

        consecutivo = datos.get("consecutivo_soporte_activacion") or datos.get("consecutivo")
        ahora_co = datetime.now(COLOMBIA_TZ)
        anio_act = ahora_co.year
        f_act_raw = datos.get("fecha_activacion")
        if f_act_raw:
            m_yr = re.search(r"(20\d{2})", str(f_act_raw))
            if m_yr:
                anio_act = int(m_yr.group(1))
        numero_soporte = f"ACT-{anio_act}-{int(consecutivo):06d}" if consecutivo else ""
        fecha_gen = ahora_co.strftime("%d/%m/%Y – %H:%M:%S")

        if is_soc:
            return {
                "EXPEDIENTE": clean_val(datos.get("no_expd")),
                "RAZON_SOCIAL": clean_val(datos.get("razon_social") or datos.get("nombre_completo")),
                "NIT": clean_val(datos.get("nit") or datos.get("no_documento")),
                "TIPO": clean_val(datos.get("tipo_asociado")),
                "CORREO": clean_val(datos.get("correo")),
                "FECHA_EMISION": clean_date(datos.get("fecha_emision")),
                "TIPO_REGISTRO": clean_val(datos.get("tipo_sociedad")),
                "INSCRIPCION": clean_val(datos.get("inscripcion") or datos.get("no_tarjeta")),
                "FECHA_RADICACION": clean_date(datos.get("fecha_radicacion")),
                "ESTADO_TARJETA": clean_val(datos.get("estado_tarjeta") or datos.get("estado")),
                "ESTADO_SOCIEDAD": clean_val(datos.get("estado_sociedad")),
                "RESOLUCION": clean_val(datos.get("resolucion")),
                "FECHA_RESOLUCION": clean_date(datos.get("fecha_resolucion")),
                "ACTA_JCC": clean_val(datos.get("acta_jcc")),
                "ESTADO_SOLICITUD": clean_val(datos.get("estado_solicitud")),
                "TIPO_SOLICITUD": clean_val(datos.get("tipo_solicitud")),
                "FECHA_ACTIVACION": clean_date(datos.get("fecha_activacion")),
                "NUMERO_SOPORTE": numero_soporte,
                "FECHA_GENERACION": fecha_gen,
            }

        nombre_comp = clean_val(datos.get("nombre_completo"))
        if not nombre_comp:
            noms = clean_val(datos.get("nombres"))
            ap1 = clean_val(datos.get("primer_apellido"))
            ap2 = clean_val(datos.get("segundo_apellido"))
            nombre_comp = " ".join(x for x in (noms, ap1, ap2) if x)

        return {
            "TARJETA_PROFESIONAL": clean_val(datos.get("no_tarjeta")),
            "NOMBRE_COMPLETO": nombre_comp,
            "EXPEDIENTE": clean_val(datos.get("no_expd")),
            "TIPO": clean_val(datos.get("tipo_asociado")),
            "FECHA_EMISION": clean_date(datos.get("fecha_emision")),
            "TIPO_IDENTIFICACION": cls._format_tipo_identificacion(datos.get("tipo_documento")),
            "NUMERO_IDENTIFICACION": clean_val(datos.get("no_documento")),
            "CORREO": clean_val(datos.get("correo")),
            "UNIVERSIDAD": clean_val(datos.get("universidad")),
            "ESTADO_TARJETA": clean_val(datos.get("estado_tarjeta") or datos.get("estado")),
            "ESTADO_REGISTRO": clean_val(datos.get("estado_contador")),
            "RESOLUCION": clean_val(datos.get("resolucion")),
            "FECHA_ESTADO": clean_date(datos.get("fecha_estado")),
            "FECHA_RADICACION": clean_date(datos.get("fecha_radicacion")),
            "FECHA_RESOLUCION": clean_date(datos.get("fecha_resolucion")),
            "ACTA_JCC": clean_val(datos.get("acta_jcc")),
            "FECHA_GRADO": clean_date(datos.get("fecha_grado")),
            "SECCIONAL": clean_val(datos.get("seccional")),
            "FECHA_ACTIVACION": clean_date(datos.get("fecha_activacion")),
            "NUMERO_SOPORTE": numero_soporte,
            "FECHA_GENERACION": fecha_gen,
        }

    @staticmethod
    def _reemplazar_placeholders(texto: str, mapa: Dict[str, str]) -> str:
        if not texto:
            return ""
        pattern = re.compile(r"\{\s*([A-Za-z0-9_ÁÉÍÓÚÑáéíóúñ]+)\s*\}")
        return pattern.sub(lambda m: mapa.get(m.group(1).strip(), ""), texto)

    @staticmethod
    def _load_part_rels(zf: zipfile.ZipFile, part_path: str) -> Dict[str, str]:
        """Carga el mapa {rId: ruta_en_zip} del archivo .rels asociado a una parte OOXML."""
        names_set = set(zf.namelist())
        names_lower_map = {n.lower(): n for n in names_set}
        part_dir = os.path.dirname(part_path).replace("\\", "/")
        part_base = os.path.basename(part_path)
        rels_path = f"{part_dir}/_rels/{part_base}.rels" if part_dir else f"_rels/{part_base}.rels"
        actual_rels = rels_path if rels_path in names_set else names_lower_map.get(rels_path.lower())
        rels_map: Dict[str, str] = {}
        if not actual_rels:
            return rels_map
        try:
            rels_tree = ET.fromstring(zf.read(actual_rels))
            for rel in rels_tree:
                rid = rel.get("Id")
                target = rel.get("Target")
                if not rid or not target or target.startswith(("http://", "https://", "mailto:")):
                    continue
                clean = target.replace("\\", "/")
                if clean.startswith("/"):
                    resolved = clean.lstrip("/")
                else:
                    resolved = os.path.normpath(f"{part_dir}/{clean}" if part_dir else clean).replace("\\", "/")
                if resolved in names_set:
                    rels_map[rid] = resolved
                elif resolved.lower() in names_lower_map:
                    rels_map[rid] = names_lower_map[resolved.lower()]
        except Exception:
            pass
        return rels_map

    @staticmethod
    def _parse_color_hex(rPr: Optional[ET.Element], default: str = "#0f172a") -> str:
        if rPr is None:
            return default
        col = rPr.find(f"{W_NS}color")
        if col is None:
            return default
        val = str(col.get(f"{W_NS}val") or "").strip().lstrip("#")
        if len(val) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in val):
            return f"#{val}"
        return default

    @staticmethod
    def _resolve_pdf_font(font_name: str, is_bold: bool, is_italic: bool) -> str:
        low = (font_name or "").lower()
        if any(k in low for k in ("times", "georgia", "cambria", "garamond", "serif")):
            if is_bold and is_italic:
                return "Times-BoldItalic"
            if is_bold:
                return "Times-Bold"
            if is_italic:
                return "Times-Italic"
            return "Times-Roman"
        if any(k in low for k in ("courier", "consolas", "mono")):
            if is_bold and is_italic:
                return "Courier-BoldOblique"
            if is_bold:
                return "Courier-Bold"
            if is_italic:
                return "Courier-Oblique"
            return "Courier"
        if is_bold and is_italic:
            return "Helvetica-BoldOblique"
        if is_bold:
            return "Helvetica-Bold"
        if is_italic:
            return "Helvetica-Oblique"
        return "Helvetica"

    @classmethod
    def _extract_run_style(cls, rPr: Optional[ET.Element], default_sz: float = 10.0) -> Dict[str, Any]:
        is_bold = False
        is_italic = False
        is_underline = False
        sz_pt = default_sz
        font_name = "Helvetica"
        color_hex = "#0f172a"

        if rPr is not None:
            b_el = rPr.find(f"{W_NS}b")
            is_bold = b_el is not None and str(b_el.get(f"{W_NS}val", "1")).lower() not in ("0", "false")
            i_el = rPr.find(f"{W_NS}i")
            is_italic = i_el is not None and str(i_el.get(f"{W_NS}val", "1")).lower() not in ("0", "false")
            u_el = rPr.find(f"{W_NS}u")
            is_underline = u_el is not None and str(u_el.get(f"{W_NS}val", "single")).lower() != "none"
            sz_el = rPr.find(f"{W_NS}sz")
            if sz_el is not None and sz_el.get(f"{W_NS}val"):
                try:
                    sz_pt = float(sz_el.get(f"{W_NS}val", str(default_sz * 2))) / 2.0
                except Exception:
                    pass
            rfonts = rPr.find(f"{W_NS}rFonts")
            if rfonts is not None:
                font_name = rfonts.get(f"{W_NS}ascii") or rfonts.get(f"{W_NS}hAnsi") or font_name
            color_hex = cls._parse_color_hex(rPr, "#0f172a")

        return {
            "bold": is_bold,
            "italic": is_italic,
            "underline": is_underline,
            "size": sz_pt,
            "font_family": font_name,
            "pdf_font": cls._resolve_pdf_font(font_name, is_bold, is_italic),
            "color": color_hex,
        }

    @classmethod
    def _runs_to_html(cls, runs: List[Tuple[str, Dict[str, Any]]], mapa: Dict[str, str]) -> str:
        """
        Convierte una lista de (texto, estilo) en HTML seguro para ReportLab Paragraph,
        reemplazando {PALABRA_CLAVE} incluso si Word dividió el placeholder en varios runs.
        """
        if not runs:
            return ""

        texts = [t for t, _ in runs]
        full_text = "".join(texts)
        if "{" in full_text:
            pattern = re.compile(r"\{\s*([A-Za-z0-9_ÁÉÍÓÚÑáéíóúñ]+)\s*\}")
            matches = list(pattern.finditer(full_text))
            if matches:
                spans: List[Tuple[int, int, int]] = []
                pos = 0
                for idx, txt in enumerate(texts):
                    spans.append((pos, pos + len(txt), idx))
                    pos += len(txt)
                for m in reversed(matches):
                    m_start, m_end = m.start(), m.end()
                    val = mapa.get(m.group(1).strip(), "")
                    ov = [(s, e, i) for s, e, i in spans if e > m_start and s < m_end]
                    if not ov:
                        continue
                    fs, _, fi = ov[0]
                    ls, _, li = ov[-1]
                    if fi == li:
                        cur = texts[fi]
                        texts[fi] = cur[: m_start - fs] + val + cur[m_end - fs :]
                    else:
                        texts[fi] = texts[fi][: m_start - fs] + val
                        for _, _, mi in ov[1:-1]:
                            texts[mi] = ""
                        texts[li] = texts[li][m_end - ls :]

        parts: List[str] = []
        for txt, st in zip(texts, [s for _, s in runs]):
            if not txt:
                continue
            esc = xml_escape(txt).replace("\n", "<br/>")
            font_tag = f'<font name="{st["pdf_font"]}" size="{st["size"]:.1f}" color="{st["color"]}">'
            inner = f"<u>{esc}</u>" if st["underline"] else esc
            parts.append(f"{font_tag}{inner}</font>")
        return "".join(parts)

    @staticmethod
    def _extract_drawing_image(
        drawing: ET.Element,
        zf: zipfile.ZipFile,
        rels_map: Dict[str, str],
    ) -> Optional[Dict[str, Any]]:
        """Extrae imagen, tamaño real (en pt) y posicionamiento desde un elemento <w:drawing>."""
        blip = drawing.find(f".//{A_NS}blip")
        if blip is None:
            return None
        rid = blip.get(f"{R_NS}embed") or blip.get(f"{R_NS}link")
        media_path = rels_map.get(rid or "")
        if not media_path:
            return None
        try:
            reader = ImageReader(io.BytesIO(zf.read(media_path)))
            iw_px, ih_px = reader.getSize()
        except Exception:
            return None

        EMU_PER_PT = 12700.0
        anchor = drawing.find(f"{WP_NS}anchor")
        inline = drawing.find(f"{WP_NS}inline")
        container = anchor if anchor is not None else inline

        w_pt = float(iw_px) * 0.75
        h_pt = float(ih_px) * 0.75
        if container is not None:
            ext = container.find(f"{WP_NS}extent")
            if ext is not None:
                try:
                    cx = float(ext.get("cx") or 0)
                    cy = float(ext.get("cy") or 0)
                    if cx > 0 and cy > 0:
                        w_pt = cx / EMU_PER_PT
                        h_pt = cy / EMU_PER_PT
                except Exception:
                    pass

        is_behind = anchor is not None and str(anchor.get("behindDoc", "0")).lower() in ("1", "true")
        pos_h_align = None
        pos_v_align = None
        pos_h_off = None
        pos_v_off = None
        if anchor is not None:
            ph = anchor.find(f"{WP_NS}positionH")
            if ph is not None:
                al = ph.find(f"{WP_NS}align")
                off = ph.find(f"{WP_NS}posOffset")
                if al is not None and al.text:
                    pos_h_align = al.text.strip().lower()
                elif off is not None and off.text:
                    try:
                        pos_h_off = float(off.text) / EMU_PER_PT
                    except Exception:
                        pass
            pv = anchor.find(f"{WP_NS}positionV")
            if pv is not None:
                al = pv.find(f"{WP_NS}align")
                off = pv.find(f"{WP_NS}posOffset")
                if al is not None and al.text:
                    pos_v_align = al.text.strip().lower()
                elif off is not None and off.text:
                    try:
                        pos_v_off = float(off.text) / EMU_PER_PT
                    except Exception:
                        pass

        return {
            "reader": reader,
            "w_pt": w_pt,
            "h_pt": h_pt,
            "is_anchor": anchor is not None,
            "is_behind": is_behind,
            "pos_h_align": pos_h_align,
            "pos_v_align": pos_v_align,
            "pos_h_off": pos_h_off,
            "pos_v_off": pos_v_off,
        }

    def _render_docx_header(
        self,
        c: canvas.Canvas,
        zf: zipfile.ZipFile,
        hdr_path: Optional[str],
        mapa: Dict[str, str],
        w_page: float,
        h_page: float,
        x_left: float,
        x_right: float,
        width_body: float,
        margin_header: float,
        default_sz: float,
    ) -> None:
        """Renderiza el encabezado real (word/header*.xml) con sus imágenes, marca de agua y texto."""
        if not hdr_path:
            return
        try:
            hdr_tree = ET.fromstring(zf.read(hdr_path))
        except Exception:
            return
        rels_map = self._load_part_rels(zf, hdr_path)

        # 1. Imágenes de fondo (behindDoc="1") y marcas de agua VML (<v:imagedata>)
        for drawing in hdr_tree.iter(f"{W_NS}drawing"):
            info = self._extract_drawing_image(drawing, zf, rels_map)
            if not info or not info["is_behind"]:
                continue
            w_img, h_img = info["w_pt"], info["h_pt"]
            if info["pos_h_align"] == "center":
                x_img = (w_page - w_img) / 2.0
            elif info["pos_h_align"] == "right":
                x_img = x_right - w_img
            elif info["pos_h_align"] == "left":
                x_img = x_left
            elif info["pos_h_off"] is not None:
                x_img = info["pos_h_off"]
            else:
                x_img = (w_page - w_img) / 2.0

            if info["pos_v_align"] == "center":
                y_img = (h_page - h_img) / 2.0
            elif info["pos_v_align"] == "top":
                y_img = h_page - margin_header - h_img
            elif info["pos_v_align"] == "bottom":
                y_img = margin_header
            elif info["pos_v_off"] is not None:
                y_img = h_page - info["pos_v_off"] - h_img
            else:
                y_img = (h_page - h_img) / 2.0

            c.saveState()
            c.drawImage(info["reader"], x_img, y_img, width=w_img, height=h_img, mask="auto", preserveAspectRatio=True, anchor="c")
            c.restoreState()

        for img_data in hdr_tree.iter(f"{V_NS}imagedata"):
            rid = img_data.get(f"{R_NS}id")
            media_path = rels_map.get(rid or "")
            if not media_path:
                continue
            try:
                reader = ImageReader(io.BytesIO(zf.read(media_path)))
                c.saveState()
                c.drawImage(reader, x_left + 15, 120, width=width_body - 30, height=h_page - 240, mask="auto", preserveAspectRatio=True, anchor="c")
                c.restoreState()
            except Exception:
                pass

        # 2. Imágenes en primer plano y párrafos de texto del encabezado
        y_hdr = h_page - margin_header
        for p in hdr_tree.findall(f"{W_NS}p"):
            pPr = p.find(f"{W_NS}pPr")
            jc_val = "left"
            if pPr is not None:
                jc = pPr.find(f"{W_NS}jc")
                if jc is not None and jc.get(f"{W_NS}val"):
                    jc_val = jc.get(f"{W_NS}val", "left")

            for drawing in p.iter(f"{W_NS}drawing"):
                info = self._extract_drawing_image(drawing, zf, rels_map)
                if not info or info["is_behind"]:
                    continue
                w_img, h_img = info["w_pt"], info["h_pt"]
                if w_img > width_body:
                    scale = width_body / w_img
                    w_img *= scale
                    h_img *= scale
                if jc_val == "right":
                    x_img = x_right - w_img
                elif jc_val == "center":
                    x_img = (w_page - w_img) / 2.0
                else:
                    x_img = x_left
                y_img = max(h_page - margin_header - h_img - 10.0, y_hdr - h_img)
                c.drawImage(info["reader"], x_img, y_img, width=w_img, height=h_img, mask="auto", preserveAspectRatio=True, anchor="c")
                y_hdr = min(y_hdr, y_img - 4.0)

            txt_check = "".join(t.text for t in p.iter(f"{W_NS}t") if t.text)
            if txt_check.strip():
                y_hdr = self._render_docx_paragraph(
                    c, p, mapa, zf, rels_map, x_left, x_right, width_body, w_page, h_page, y_hdr,
                    margin_top=margin_header, margin_bottom=20.0, default_sz=default_sz,
                    default_after=2.0, draw_page_chrome=lambda: None, allow_page_break=False,
                )

    def _render_docx_footer(
        self,
        c: canvas.Canvas,
        zf: zipfile.ZipFile,
        ftr_path: Optional[str],
        mapa: Dict[str, str],
        w_page: float,
        h_page: float,
        x_left: float,
        x_right: float,
        width_body: float,
        margin_footer: float,
        default_sz: float,
    ) -> None:
        """Renderiza el pie de página real (word/footer*.xml) con colores, tabuladores e imágenes."""
        if not ftr_path:
            return
        try:
            ftr_tree = ET.fromstring(zf.read(ftr_path))
        except Exception:
            return
        rels_map = self._load_part_rels(zf, ftr_path)
        p_elems = ftr_tree.findall(f"{W_NS}p")
        non_empty = [
            p for p in p_elems
            if "".join(t.text for t in p.iter(f"{W_NS}t") if t.text).strip() or p.find(f".//{W_NS}drawing") is not None
        ]
        if not non_empty:
            return

        # Estimar altura total para posicionar desde margin_footer hacia arriba
        est_height = len(non_empty) * (default_sz + 5.0)
        y_ftr = max(margin_footer + est_height, 42.0 + est_height)
        for p in non_empty:
            y_ftr = self._render_docx_paragraph(
                c, p, mapa, zf, rels_map, x_left, x_right, width_body, w_page, h_page, y_ftr,
                margin_top=20.0, margin_bottom=10.0, default_sz=default_sz,
                default_after=2.0, draw_page_chrome=lambda: None, allow_page_break=False,
            )

    @classmethod
    def _reemplazar_placeholders_xml_bytes(cls, xml_bytes: bytes, mapa: Dict[str, str]) -> bytes:
        """
        Reemplaza placeholders {PALABRA_CLAVE} directamente sobre los nodos <w:t> de un XML OOXML
        sin alterar el resto de la estructura del documento (marcas de agua, imágenes, estilos,
        tablas, bordes, encabezados ni posicionamiento flotante).
        Soporta placeholders que Microsoft Word haya partido en múltiples <w:r><w:t>.
        """
        if not xml_bytes or b"{" not in xml_bytes:
            return xml_bytes

        pattern = re.compile(r"\{\s*([A-Za-z0-9_ÁÉÍÓÚÑáéíóúñ]+)\s*\}")
        xml_space_attr = "{http://www.w3.org/XML/1998/namespace}space"

        if LXML_ET is not None:
            parser = LXML_ET.XMLParser(remove_blank_text=False, resolve_entities=False)
            root = LXML_ET.fromstring(xml_bytes, parser=parser)
        else:
            root = ET.fromstring(xml_bytes)

        changed = False
        for p in root.iter(f"{W_NS}p"):
            t_nodes = list(p.iter(f"{W_NS}t"))
            if not t_nodes:
                continue

            spans: List[Tuple[Any, int, int]] = []
            parts: List[str] = []
            cursor = 0
            for t in t_nodes:
                txt = t.text or ""
                end = cursor + len(txt)
                spans.append((t, cursor, end))
                parts.append(txt)
                cursor = end

            full_text = "".join(parts)
            if "{" not in full_text:
                continue

            matches = list(pattern.finditer(full_text))
            if not matches:
                continue

            # Procesar de atrás hacia adelante para no invalidar offsets de otros matches
            for m in reversed(matches):
                key = m.group(1).strip()
                replacement = mapa.get(key, "")
                m_start, m_end = m.start(), m.end()

                overlapping = [
                    (idx, node, s, e)
                    for idx, (node, s, e) in enumerate(spans)
                    if e > m_start and s < m_end
                ]
                if not overlapping:
                    continue

                first_idx, first_node, first_s, first_e = overlapping[0]
                first_txt = first_node.text or ""
                prefix = first_txt[: max(0, m_start - first_s)]

                if len(overlapping) == 1:
                    suffix = first_txt[max(0, m_end - first_s) :]
                    new_txt = prefix + replacement + suffix
                    first_node.text = new_txt
                    if new_txt != new_txt.strip():
                        first_node.set(xml_space_attr, "preserve")
                else:
                    new_first = prefix + replacement
                    first_node.text = new_first
                    if new_first != new_first.strip():
                        first_node.set(xml_space_attr, "preserve")

                    for _, mid_node, _, _ in overlapping[1:-1]:
                        mid_node.text = ""

                    _, last_node, last_s, _ = overlapping[-1]
                    last_txt = last_node.text or ""
                    last_suffix = last_txt[max(0, m_end - last_s) :]
                    last_node.text = last_suffix
                    if last_suffix and last_suffix != last_suffix.strip():
                        last_node.set(xml_space_attr, "preserve")

                changed = True

        if not changed:
            return xml_bytes

        if LXML_ET is not None:
            return LXML_ET.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    @classmethod
    def reemplazar_placeholders_docx(cls, docx_bytes: bytes, mapa: Dict[str, str]) -> bytes:
        """
        Toma el paquete .docx original y devuelve un nuevo .docx en memoria preservando
        byte a byte todas las imágenes, marcas de agua, relaciones, estilos y configuración,
        reemplazando únicamente los placeholders {CLAVE} en los XML de texto.
        """
        xml_pattern = re.compile(r"^word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml$", re.IGNORECASE)
        out_buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zin:
            with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for info in zin.infolist():
                    data = zin.read(info.filename)
                    if xml_pattern.match(info.filename):
                        try:
                            data = cls._reemplazar_placeholders_xml_bytes(data, mapa)
                        except Exception as e_xml:
                            logger.warning(
                                "[ConstanciaActivacionPdf] Error reemplazando placeholders en %s: %s",
                                info.filename,
                                e_xml,
                            )
                    zout.writestr(info, data)
        out_buf.seek(0)
        return out_buf.getvalue()

    @staticmethod
    def convertir_docx_a_pdf_libreoffice(docx_bytes: bytes, timeout_sec: int = 45) -> Optional[bytes]:
        """
        Convierte un .docx a PDF usando LibreOffice Writer en modo headless con perfil
        temporal aislado por ejecución (seguro para concurrencia y contenedores sin root).
        """
        soffice_bin = shutil.which("soffice") or shutil.which("libreoffice")
        if not soffice_bin:
            return None

        try:
            with tempfile.TemporaryDirectory(prefix="jcc_docx_") as tmpdir:
                input_path = os.path.join(tmpdir, "soporte.docx")
                profile_dir = os.path.join(tmpdir, "lo_profile")
                os.makedirs(profile_dir, exist_ok=True)
                with open(input_path, "wb") as fh:
                    fh.write(docx_bytes)

                profile_uri = Path(profile_dir).resolve().as_uri()
                cmd = [
                    soffice_bin,
                    "--headless",
                    "--nologo",
                    "--nodefault",
                    "--norestore",
                    "--nolockcheck",
                    f"-env:UserInstallation={profile_uri}",
                    "--convert-to",
                    "pdf:writer_pdf_Export",
                    "--outdir",
                    tmpdir,
                    input_path,
                ]
                proc = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=timeout_sec,
                    check=False,
                )
                output_pdf = os.path.join(tmpdir, "soporte.pdf")
                if proc.returncode == 0 and os.path.isfile(output_pdf):
                    with open(output_pdf, "rb") as pf:
                        pdf_bytes = pf.read()
                    if pdf_bytes.startswith(b"%PDF"):
                        return pdf_bytes
                logger.warning(
                    "[ConstanciaActivacionPdf] LibreOffice no generó PDF válido (rc=%s): %s",
                    proc.returncode,
                    (proc.stderr or b"").decode("utf-8", errors="ignore")[:400],
                )
        except Exception as e_lo:
            logger.warning("[ConstanciaActivacionPdf] Error invocando LibreOffice headless: %s", e_lo)
        return None

    def generar_pdf_desde_docx(self, docx_bytes: Optional[bytes], datos: Dict[str, Any]) -> bytes:
        """
        Reemplaza los placeholders directamente sobre el archivo Word (.docx) original
        sin alterar marcas de agua, imágenes ni formato, y lo convierte fielmente a PDF
        con LibreOffice headless. Si LibreOffice no estuviera disponible, usa ReportLab
        como respaldo automático.
        """
        if not docx_bytes:
            return self.generar_pdf(datos)

        tipo = str(datos.get("tipo_tarjeta") or datos.get("tipo") or "contadores").lower()
        mapa = self.construir_mapa_reemplazo(datos, tipo)

        try:
            docx_reemplazado = self.reemplazar_placeholders_docx(docx_bytes, mapa)
            pdf_lo = self.convertir_docx_a_pdf_libreoffice(docx_reemplazado)
            if pdf_lo:
                return pdf_lo
        except Exception as e_in_place:
            logger.warning(
                "[ConstanciaActivacionPdf] Fallback a ReportLab por error en conversión DOCX->PDF: %s",
                e_in_place,
            )

        try:
            with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
                doc_xml = zf.read("word/document.xml")
                doc_rels = self._load_part_rels(zf, "word/document.xml")

                # Leer tamaño de fuente y espaciado por defecto desde word/styles.xml
                default_sz = 10.0
                default_after = 4.0
                if "word/styles.xml" in zf.namelist():
                    try:
                        st_tree = ET.fromstring(zf.read("word/styles.xml"))
                        rpr_def = st_tree.find(f".//{W_NS}rPrDefault/{W_NS}rPr")
                        if rpr_def is not None:
                            sz_def = rpr_def.find(f"{W_NS}sz")
                            if sz_def is not None and sz_def.get(f"{W_NS}val"):
                                default_sz = float(sz_def.get(f"{W_NS}val", "20")) / 2.0
                        ppr_def = st_tree.find(f".//{W_NS}pPrDefault/{W_NS}pPr/{W_NS}spacing")
                        if ppr_def is not None and ppr_def.get(f"{W_NS}after"):
                            default_after = float(ppr_def.get(f"{W_NS}after", "80")) / 20.0
                    except Exception:
                        pass

                tree = ET.fromstring(doc_xml)
                body = tree.find(f"{W_NS}body")
                if body is None:
                    return self.generar_pdf(datos)

                # Leer geometría real de página y referencias a header/footer desde <w:sectPr>
                sectPr = body.find(f"{W_NS}sectPr")
                w_page, h_page = letter  # 612 x 792 pt
                margin_top = 108.0
                margin_bottom = 72.0
                margin_left = 65.0
                margin_right = 65.0
                margin_header = 30.0
                margin_footer = 35.0
                hdr_path: Optional[str] = None
                ftr_path: Optional[str] = None

                if sectPr is not None:
                    pgSz = sectPr.find(f"{W_NS}pgSz")
                    if pgSz is not None:
                        try:
                            w_tw = float(pgSz.get(f"{W_NS}w") or 12240)
                            h_tw = float(pgSz.get(f"{W_NS}h") or 15840)
                            if w_tw > 0 and h_tw > 0:
                                w_page, h_page = w_tw / 20.0, h_tw / 20.0
                        except Exception:
                            pass
                    pgMar = sectPr.find(f"{W_NS}pgMar")
                    if pgMar is not None:
                        for attr, var_name in (
                            ("top", "top"), ("bottom", "bottom"),
                            ("left", "left"), ("right", "right"),
                            ("header", "header"), ("footer", "footer"),
                        ):
                            raw_v = pgMar.get(f"{W_NS}{attr}")
                            if raw_v:
                                try:
                                    val_pt = abs(float(raw_v)) / 20.0
                                    if var_name == "top":
                                        margin_top = val_pt
                                    elif var_name == "bottom":
                                        margin_bottom = val_pt
                                    elif var_name == "left":
                                        margin_left = val_pt
                                    elif var_name == "right":
                                        margin_right = val_pt
                                    elif var_name == "header":
                                        margin_header = val_pt
                                    elif var_name == "footer":
                                        margin_footer = val_pt
                                except Exception:
                                    pass

                    for href in sectPr.findall(f"{W_NS}headerReference"):
                        if href.get(f"{W_NS}type", "default") == "default":
                            hdr_path = doc_rels.get(href.get(f"{R_NS}id") or "")
                            break
                    for fref in sectPr.findall(f"{W_NS}footerReference"):
                        if fref.get(f"{W_NS}type", "default") == "default":
                            ftr_path = doc_rels.get(fref.get(f"{R_NS}id") or "")
                            break

                x_left = margin_left
                x_right = w_page - margin_right
                width_body = max(100.0, x_right - x_left)

                buffer = io.BytesIO()
                c = canvas.Canvas(buffer, pagesize=(w_page, h_page))

                def draw_page_chrome():
                    self._render_docx_header(
                        c, zf, hdr_path, mapa, w_page, h_page, x_left, x_right, width_body, margin_header, default_sz
                    )
                    self._render_docx_footer(
                        c, zf, ftr_path, mapa, w_page, h_page, x_left, x_right, width_body, margin_footer, default_sz
                    )

                draw_page_chrome()
                y = h_page - margin_top

                for elem in body:
                    tag = elem.tag.split("}")[-1]
                    if tag == "p":
                        y = self._render_docx_paragraph(
                            c, elem, mapa, zf, doc_rels, x_left, x_right, width_body, w_page, h_page, y,
                            margin_top=margin_top, margin_bottom=margin_bottom, default_sz=default_sz,
                            default_after=default_after, draw_page_chrome=draw_page_chrome,
                        )
                    elif tag == "tbl":
                        y = self._render_docx_table(
                            c, elem, mapa, x_left, x_right, width_body, h_page, y,
                            margin_top=margin_top, margin_bottom=margin_bottom, default_sz=default_sz,
                            draw_page_chrome=draw_page_chrome,
                        )

                c.showPage()
                c.save()
                buffer.seek(0)
                return buffer.getvalue()
        except Exception as e_docx:
            print(f"[ConstanciaActivacionPdfService] Fallback a generador por defecto tras error en .docx: {e_docx}")
            return self.generar_pdf(datos)

    def _render_docx_paragraph(
        self,
        c: canvas.Canvas,
        p_elem: ET.Element,
        mapa: Dict[str, str],
        zf: zipfile.ZipFile,
        rels_map: Dict[str, str],
        x_left: float,
        x_right: float,
        width_body: float,
        w_page: float,
        h_page: float,
        y: float,
        margin_top: float,
        margin_bottom: float,
        default_sz: float,
        default_after: float,
        draw_page_chrome,
        allow_page_break: bool = True,
    ) -> float:
        pPr = p_elem.find(f"{W_NS}pPr")
        jc_val = "left"
        before_pt = 0.0
        after_pt = default_after
        line_mult = 1.35
        indent_left = 0.0
        is_list_item = False
        tab_stops: List[Tuple[str, float]] = []

        if pPr is not None:
            jc = pPr.find(f"{W_NS}jc")
            if jc is not None and jc.get(f"{W_NS}val"):
                jc_val = jc.get(f"{W_NS}val", "left")
            spacing = pPr.find(f"{W_NS}spacing")
            if spacing is not None:
                if spacing.get(f"{W_NS}before"):
                    try:
                        before_pt = float(spacing.get(f"{W_NS}before", "0")) / 20.0
                    except Exception:
                        pass
                if spacing.get(f"{W_NS}after"):
                    try:
                        after_pt = float(spacing.get(f"{W_NS}after", str(default_after * 20))) / 20.0
                    except Exception:
                        pass
                if spacing.get(f"{W_NS}line"):
                    try:
                        line_val = float(spacing.get(f"{W_NS}line", "240"))
                        line_rule = str(spacing.get(f"{W_NS}lineRule") or "auto").lower()
                        if line_rule == "auto" and line_val > 0:
                            line_mult = max(1.1, min(2.5, line_val / 240.0 * 1.15))
                    except Exception:
                        pass
            ind = pPr.find(f"{W_NS}ind")
            if ind is not None and ind.get(f"{W_NS}left"):
                try:
                    indent_left = max(0.0, float(ind.get(f"{W_NS}left", "0")) / 20.0)
                except Exception:
                    pass
            if pPr.find(f"{W_NS}numPr") is not None:
                is_list_item = True
                indent_left = max(indent_left, 14.0)
            tabs = pPr.find(f"{W_NS}tabs")
            if tabs is not None:
                for tab_el in tabs.findall(f"{W_NS}tab"):
                    tval = str(tab_el.get(f"{W_NS}val") or "left").lower()
                    if tval == "clear":
                        continue
                    if tab_el.get(f"{W_NS}pos"):
                        try:
                            tab_stops.append((tval, float(tab_el.get(f"{W_NS}pos", "3600")) / 20.0))
                        except Exception:
                            pass

        # Renderizar imágenes inline dentro del párrafo (si el cuerpo contiene <w:drawing>)
        for drawing in p_elem.findall(f".//{W_NS}drawing"):
            info = self._extract_drawing_image(drawing, zf, rels_map)
            if not info or info["is_behind"]:
                continue
            w_img, h_img = info["w_pt"], info["h_pt"]
            if w_img > width_body:
                scale = width_body / w_img
                w_img *= scale
                h_img *= scale
            if allow_page_break and y - h_img < margin_bottom:
                c.showPage()
                draw_page_chrome()
                y = h_page - margin_top
            if jc_val == "center":
                x_img = x_left + (width_body - w_img) / 2.0
            elif jc_val == "right":
                x_img = x_right - w_img
            else:
                x_img = x_left + indent_left
            y -= before_pt
            c.drawImage(info["reader"], x_img, y - h_img, width=w_img, height=h_img, mask="auto", preserveAspectRatio=True, anchor="c")
            y -= h_img + max(4.0, after_pt)
            before_pt = 0.0

        # Extraer runs (incluyendo hyperlinks) preservando estilo por run y separando por <w:tab>
        segments: List[List[Tuple[str, Dict[str, Any]]]] = [[]]
        max_font_sz = default_sz
        run_elems: List[ET.Element] = []
        for child in p_elem:
            ctag = child.tag.split("}")[-1]
            if ctag == "r":
                run_elems.append(child)
            elif ctag in ("hyperlink", "ins", "smartTag", "sdt"):
                run_elems.extend(child.iter(f"{W_NS}r"))

        for r in run_elems:
            st = self._extract_run_style(r.find(f"{W_NS}rPr"), default_sz)
            if st["size"] > max_font_sz:
                max_font_sz = st["size"]
            for child in r:
                ctag = child.tag.split("}")[-1]
                if ctag == "tab":
                    segments.append([])
                elif ctag == "br":
                    segments[-1].append(("\n", st))
                elif ctag == "t" and child.text:
                    segments[-1].append((child.text, st))

        full_raw = "".join("".join(t for t, _ in seg) for seg in segments)
        if not full_raw.strip():
            return y - max(4.0, before_pt + after_pt)

        if is_list_item and segments[0]:
            first_st = segments[0][0][1]
            segments[0].insert(0, ("• ", first_st))

        eff_left = x_left + indent_left
        eff_width = max(60.0, x_right - eff_left)

        y -= before_pt
        if allow_page_break and y < margin_bottom + max_font_sz:
            c.showPage()
            draw_page_chrome()
            y = h_page - margin_top

        # Caso 1: Párrafo con tabuladores (ej. "Etiqueta:\tValor" o pie "izq\tder")
        if len(segments) >= 2:
            left_html = self._runs_to_html(segments[0], mapa)
            right_runs = [item for seg in segments[1:] for item in seg]
            right_html = self._runs_to_html(right_runs, mapa)

            left_plain = self._reemplazar_placeholders("".join(t for t, _ in segments[0]), mapa)
            left_st = segments[0][0][1] if segments[0] else {"pdf_font": "Helvetica", "size": max_font_sz, "color": "#0f172a"}
            right_st = right_runs[0][1] if right_runs else {"pdf_font": "Helvetica", "size": max_font_sz, "color": "#0f172a"}

            tab_align, tab_pos = tab_stops[0] if tab_stops else ("left", None)
            label_w = c.stringWidth(left_plain, left_st["pdf_font"], left_st["size"])

            if tab_align == "right":
                # Ej. pie de página con texto izquierdo y texto alineado a la derecha
                target_right = min(x_right, eff_left + tab_pos) if tab_pos is not None else x_right
                right_plain = self._reemplazar_placeholders("".join(t for t, _ in right_runs), mapa)
                y -= max_font_sz + 3.0
                c.setFillColor(colors.HexColor(left_st["color"]))
                c.setFont(left_st["pdf_font"], left_st["size"])
                c.drawString(eff_left, y, left_plain)
                c.setFillColor(colors.HexColor(right_st["color"]))
                c.setFont(right_st["pdf_font"], right_st["size"])
                c.drawRightString(target_right, y, right_plain)
                return y - max(2.0, after_pt)

            col_offset = tab_pos if tab_pos is not None else max(150.0, label_w + 14.0)
            if col_offset < label_w + 10.0:
                col_offset = label_w + 10.0

            p_left = Paragraph(
                left_html,
                ParagraphStyle(name="TabL", fontName=left_st["pdf_font"], fontSize=left_st["size"], leading=max_font_sz * line_mult, textColor=colors.HexColor(left_st["color"])),
            )
            rem_width = max(80.0, x_right - (eff_left + col_offset))
            p_right = Paragraph(
                right_html,
                ParagraphStyle(name="TabR", fontName=right_st["pdf_font"], fontSize=right_st["size"], leading=max_font_sz * line_mult, textColor=colors.HexColor(right_st["color"])),
            )
            _, hl = p_left.wrap(max(60.0, col_offset - 4.0), 400)
            _, hr = p_right.wrap(rem_width, 400)
            row_h = max(hl, hr)

            if allow_page_break and y - row_h < margin_bottom:
                c.showPage()
                draw_page_chrome()
                y = h_page - margin_top

            p_left.drawOn(c, eff_left, y - hl)
            p_right.drawOn(c, eff_left + col_offset, y - hr)
            return y - row_h - max(2.0, after_pt)

        # Caso 2: Párrafo continuo (centrado, justificado, derecha o izquierda) con estilos completos
        align_map = {
            "center": TA_CENTER,
            "both": TA_JUSTIFY,
            "distribute": TA_JUSTIFY,
            "right": TA_RIGHT,
        }
        base_st = segments[0][0][1] if segments[0] else {"pdf_font": "Helvetica", "size": max_font_sz, "color": "#0f172a"}
        p_style = ParagraphStyle(
            name="DocxParagraph",
            fontName=base_st["pdf_font"],
            fontSize=max_font_sz,
            leading=max_font_sz * line_mult,
            alignment=align_map.get(jc_val, TA_LEFT),
            textColor=colors.HexColor(base_st["color"]),
        )
        html_text = self._runs_to_html(segments[0], mapa)
        para = Paragraph(html_text, p_style)
        _, h_p = para.wrap(eff_width, 600)
        if allow_page_break and y - h_p < margin_bottom:
            c.showPage()
            draw_page_chrome()
            y = h_page - margin_top
        para.drawOn(c, eff_left, y - h_p)
        return y - h_p - max(2.0, after_pt)

    def _render_docx_table(
        self,
        c: canvas.Canvas,
        tbl_elem: ET.Element,
        mapa: Dict[str, str],
        x_left: float,
        x_right: float,
        width_body: float,
        h_page: float,
        y: float,
        margin_top: float,
        margin_bottom: float,
        default_sz: float,
        draw_page_chrome,
    ) -> float:
        rows = tbl_elem.findall(f"{W_NS}tr")
        if not rows:
            return y

        # Detectar si la tabla tiene bordes desactivados explícitamente
        has_borders = True
        tblPr = tbl_elem.find(f"{W_NS}tblPr")
        if tblPr is not None:
            borders = tblPr.find(f"{W_NS}tblBorders")
            if borders is not None:
                vals = {str(b.get(f"{W_NS}val") or "").lower() for b in borders}
                if vals and vals.issubset({"none", "nil"}):
                    has_borders = False

        # Anchos reales de columna desde <w:tblGrid><w:gridCol w:w="..."/>
        grid_cols: List[float] = []
        tblGrid = tbl_elem.find(f"{W_NS}tblGrid")
        if tblGrid is not None:
            for gc in tblGrid.findall(f"{W_NS}gridCol"):
                if gc.get(f"{W_NS}w"):
                    try:
                        grid_cols.append(float(gc.get(f"{W_NS}w", "2000")) / 20.0)
                    except Exception:
                        pass
        if grid_cols and sum(grid_cols) > 0:
            total_g = sum(grid_cols)
            scale = min(1.0, width_body / total_g)
            grid_cols = [w * scale for w in grid_cols]

        y -= 6.0
        pad_x = 5.0
        pad_y = 4.0

        for tr in rows:
            cells = tr.findall(f"{W_NS}tc")
            if not cells:
                continue

            if len(grid_cols) == len(cells):
                col_widths = grid_cols
            else:
                col_widths = [width_body / max(1, len(cells))] * len(cells)

            # Construir Paragraphs envueltos y calcular altura real de la fila
            cell_items: List[Tuple[List[Paragraph], float, Optional[str], float]] = []
            max_row_h = 16.0

            for idx, tc in enumerate(cells):
                cw = col_widths[idx]
                shd_hex: Optional[str] = None
                tcPr = tc.find(f"{W_NS}tcPr")
                if tcPr is not None:
                    shd = tcPr.find(f"{W_NS}shd")
                    if shd is not None:
                        fill = str(shd.get(f"{W_NS}fill") or "").strip().lstrip("#")
                        if len(fill) == 6 and fill.lower() not in ("auto", "ffffff") and all(ch in "0123456789abcdefABCDEF" for ch in fill):
                            shd_hex = f"#{fill}"

                paras: List[Paragraph] = []
                total_h = 0.0
                for p in tc.findall(f"{W_NS}p"):
                    runs: List[Tuple[str, Dict[str, Any]]] = []
                    max_sz = min(default_sz, 9.5)
                    for r in p.iter(f"{W_NS}r"):
                        st = self._extract_run_style(r.find(f"{W_NS}rPr"), min(default_sz, 9.5))
                        if st["size"] > max_sz:
                            max_sz = st["size"]
                        for ch in r:
                            ctag = ch.tag.split("}")[-1]
                            if ctag == "t" and ch.text:
                                runs.append((ch.text, st))
                            elif ctag == "br":
                                runs.append(("\n", st))
                    html = self._runs_to_html(runs, mapa)
                    if not html.strip():
                        continue
                    jc_val = "left"
                    pPr = p.find(f"{W_NS}pPr")
                    if pPr is not None:
                        jc = pPr.find(f"{W_NS}jc")
                        if jc is not None and jc.get(f"{W_NS}val"):
                            jc_val = jc.get(f"{W_NS}val", "left")
                    align_map = {"center": TA_CENTER, "right": TA_RIGHT, "both": TA_JUSTIFY}
                    para = Paragraph(
                        html,
                        ParagraphStyle(
                            name="TblCell",
                            fontName="Helvetica",
                            fontSize=max_sz,
                            leading=max_sz * 1.3,
                            alignment=align_map.get(jc_val, TA_LEFT),
                            textColor=colors.HexColor("#0f172a"),
                        ),
                    )
                    _, hp = para.wrap(max(20.0, cw - 2 * pad_x), 400)
                    paras.append(para)
                    total_h += hp + 2.0

                cell_h = max(16.0, total_h + 2 * pad_y)
                if cell_h > max_row_h:
                    max_row_h = cell_h
                cell_items.append((paras, cw, shd_hex, total_h))

            if y - max_row_h < margin_bottom:
                c.showPage()
                draw_page_chrome()
                y = h_page - margin_top

            cur_x = x_left
            row_bottom = y - max_row_h
            for paras, cw, shd_hex, _ in cell_items:
                if shd_hex:
                    c.saveState()
                    c.setFillColor(colors.HexColor(shd_hex))
                    c.rect(cur_x, row_bottom, cw, max_row_h, stroke=0, fill=1)
                    c.restoreState()
                if has_borders:
                    c.setStrokeColor(colors.HexColor("#cbd5e1"))
                    c.setLineWidth(0.5)
                    c.rect(cur_x, row_bottom, cw, max_row_h, stroke=1, fill=0)

                cur_y = y - pad_y
                for para in paras:
                    _, hp = para.wrap(max(20.0, cw - 2 * pad_x), 400)
                    para.drawOn(c, cur_x + pad_x, cur_y - hp)
                    cur_y -= hp + 2.0
                cur_x += cw

            y = row_bottom

        return y - 8.0

    def generar_pdf(self, datos: Dict[str, Any]) -> bytes:
        """
        Genera el PDF del Soporte de Activación por defecto en formato Carta.
        """
        tipo = str(datos.get("tipo_tarjeta") or datos.get("tipo") or "contadores").lower()
        is_sociedad = "sociedad" in tipo

        if is_sociedad:
            titular_label = "Razón social:"
            titular_val = str(datos.get("razon_social") or datos.get("nombre_completo") or "").strip().upper()
            tipo_doc = "NIT"
            no_doc = str(datos.get("nit") or datos.get("no_documento") or "").strip()
            registro_label = "Número de Tarjeta Profesional / Registro:"
            registro_val = str(datos.get("no_tarjeta") or datos.get("inscripcion") or datos.get("resolucion") or "-").strip()
        else:
            titular_label = "Nombre completo:"
            titular_val = str(datos.get("nombre_completo") or "").strip().upper()
            if not titular_val:
                noms = str(datos.get("nombres") or "").strip()
                ap1 = str(datos.get("primer_apellido") or "").strip()
                ap2 = str(datos.get("segundo_apellido") or "").strip()
                titular_val = f"{noms} {ap1} {ap2}".strip().upper()
            tipo_doc = str(datos.get("tipo_documento") or "CC").strip().upper()
            if "EXTRANJER" in tipo_doc or tipo_doc in ("CE", "C.E."):
                tipo_doc = "Cédula de extranjería"
            elif tipo_doc == "PPT" or "PPT" in tipo_doc:
                tipo_doc = "PPT"
            elif "CC" in tipo_doc or "CEDULA" in tipo_doc or "CÉDULA" in tipo_doc:
                tipo_doc = "Cédula de ciudadanía"
            elif "NIT" in tipo_doc:
                tipo_doc = "NIT"
            no_doc = str(datos.get("no_documento") or "").strip()
            registro_label = "Número de Tarjeta Profesional:"
            registro_val = str(datos.get("no_tarjeta") or "-").strip()

        no_expd = str(datos.get("no_expd") or "-").strip()
        consecutivo = datos.get("consecutivo_soporte_activacion") or datos.get("consecutivo")
        ahora_co = datetime.now(COLOMBIA_TZ)
        soporte_num = f"ACT-{ahora_co.year}-{int(consecutivo):06d}" if consecutivo else "Sin consecutivo"

        fecha_gen = ahora_co.strftime("%d/%m/%Y – %H:%M:%S")
        fecha_emision = self._format_datetime(datos.get("fecha_emision"))
        fecha_activacion = self._format_datetime(datos.get("fecha_activacion"))

        buffer = io.BytesIO()
        c = canvas.Canvas(buffer, pagesize=letter)
        w_page, h_page = letter
        x_left = 65.0
        x_right = 547.0
        width_body = x_right - x_left

        if os.path.exists(self.watermark_path):
            c.saveState()
            clip = c.beginPath()
            clip.rect(x_left, 60, width_body, h_page - 120)
            c.clipPath(clip, stroke=0, fill=0)
            c.drawImage(self.watermark_path, x_left + 15, 120, width=440.0, height=560.0, mask="auto")
            c.restoreState()

        if os.path.exists(self.logo_path):
            logo_w = 230.0
            logo_h = 58.0
            c.drawImage(self.logo_path, x_right - logo_w, h_page - 80, width=logo_w, height=logo_h, mask="auto")

        c.setFont("Helvetica-Bold", 12)
        c.setFillColor(colors.HexColor("#0f172a"))
        y = h_page - 120
        c.drawCentredString(w_page / 2.0, y, "UAE JUNTA CENTRAL DE CONTADORES")
        y -= 16
        c.drawCentredString(w_page / 2.0, y, "SOPORTE DE ACTIVACIÓN DE LA TARJETA PROFESIONAL")
        y -= 16
        c.drawCentredString(w_page / 2.0, y, "DIGITAL")

        y -= 36
        c.setFont("Helvetica-Bold", 10.5)
        c.drawString(x_left, y, "Número de Soporte: ")
        c.setFont("Helvetica", 10.5)
        c.drawString(x_left + 120, y, soporte_num)

        y -= 18
        c.setFont("Helvetica-Bold", 10.5)
        c.drawString(x_left, y, "Fecha y hora de generación: ")
        c.setFont("Helvetica", 10.5)
        c.drawString(x_left + 160, y, fecha_gen)

        y -= 18
        c.setFont("Helvetica-Bold", 10.5)
        c.drawString(x_left, y, "Identificador único de Registro (expediente): ")
        c.setFont("Helvetica", 10.5)
        c.drawString(x_left + 245, y, no_expd)

        y -= 34
        c.setFont("Helvetica-Bold", 11)
        c.drawString(x_left, y, "1. Identificación del titular")

        y -= 20
        c.setFont("Helvetica-Bold", 10)
        c.drawString(x_left, y, titular_label)
        c.setFont("Helvetica", 10)
        c.drawString(x_left + 150, y, titular_val)

        y -= 18
        c.setFont("Helvetica-Bold", 10)
        c.drawString(x_left, y, "Tipo de identificación:")
        c.setFont("Helvetica", 10)
        c.drawString(x_left + 150, y, tipo_doc)

        y -= 18
        c.setFont("Helvetica-Bold", 10)
        c.drawString(x_left, y, "Número de identificación:")
        c.setFont("Helvetica", 10)
        c.drawString(x_left + 150, y, no_doc)

        y -= 18
        c.setFont("Helvetica-Bold", 10)
        c.drawString(x_left, y, registro_label)
        c.setFont("Helvetica", 10)
        c.drawString(x_left + (240 if is_sociedad else 180), y, registro_val)

        y -= 32
        c.setFont("Helvetica-Bold", 11)
        c.drawString(x_left, y, "2. Información de la Tarjeta Profesional Digital")

        y -= 20
        c.setFont("Helvetica-Bold", 10)
        c.drawString(x_left, y, "Fecha y hora de emisión:")
        c.setFont("Helvetica", 10)
        c.drawString(x_left + 150, y, fecha_emision)

        y -= 18
        c.setFont("Helvetica-Bold", 10)
        c.drawString(x_left, y, "Fecha y hora de activación:")
        c.setFont("Helvetica", 10)
        c.drawString(x_left + 150, y, fecha_activacion)

        y -= 18
        c.setFont("Helvetica-Bold", 10)
        c.drawString(x_left, y, "Canal de activación:")
        c.setFont("Helvetica", 10)
        c.drawString(x_left + 150, y, "Aplicación móvil (JCC DIGITAL)")

        y -= 32
        c.setFont("Helvetica-Bold", 11)
        c.drawString(x_left, y, "3. Soporte de activación y entrega")

        style_parrafo = ParagraphStyle(
            name="SoporteTexto",
            fontName="Helvetica",
            fontSize=9.5,
            leading=14.5,
            alignment=TA_JUSTIFY,
            textColor=colors.HexColor("#1e293b")
        )

        p1_text = (
            "De acuerdo con los registros generados por la Consola de Administración de "
            "Tarjeta Profesional Digital de la UAE Junta Central De Contadores, el titular "
            "identificado en el presente documento completó satisfactoriamente el proceso "
            "de activación de su Tarjeta Profesional Digital en la fecha y hora señaladas en "
            "este soporte."
        )
        p1 = Paragraph(p1_text, style_parrafo)
        y -= 12
        w_p1, h_p1 = p1.wrap(width_body, 100)
        p1.drawOn(c, x_left, y - h_p1)

        y = y - h_p1 - 12
        p2_text = (
            "En consecuencia, el presente documento deja soporte de la activación y puesta "
            "a disposición de la Tarjeta Profesional Digital a su titular y constituye el soporte "
            "electrónico de su entrega en el entorno digital."
        )
        p2 = Paragraph(p2_text, style_parrafo)
        w_p2, h_p2 = p2.wrap(width_body, 100)
        p2.drawOn(c, x_left, y - h_p2)

        y_footer = 42.0
        c.setFont("Helvetica-Bold", 9)
        c.setFillColor(colors.HexColor("#334155"))
        c.drawString(x_left, y_footer + 14, "Síguenos en:")

        c.setFont("Helvetica-Bold", 9.5)
        c.setFillColor(colors.HexColor("#0284c7"))
        c.drawString(x_left, y_footer, "www.jcc.gov.co")

        c.setFont("Helvetica-Bold", 11)
        c.setFillColor(colors.HexColor("#0284c7"))
        c.drawRightString(x_right, y_footer + 4, "#TuHistoriaNuestraHistoria")

        c.showPage()
        c.save()
        buffer.seek(0)
        return buffer.getvalue()
