"""
Servicio oficial de generación de PDF para Certificados de Vigencia y Antecedentes Disciplinarios.
Unidad Administrativa Especial Junta Central de Contadores (UAE JCC).
Replica con fidelidad milimétrica el diseño oficial expedido por la entidad.
"""

import os
import io
import base64
from datetime import datetime, date
from typing import Dict, Any, List, Optional
import qrcode
from PIL import Image as PILImage
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from reportlab.lib import colors
from reportlab.lib.utils import ImageReader
from reportlab.platypus import Paragraph
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_JUSTIFY
from app.core.db_config import get_public_cert_verify_url_cached


class CertificadoPdfService:
    MESES_ES = [
        "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
        "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"
    ]

    def __init__(self):
        self.assets_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "assets"
        )
        self.logo_path = os.path.join(self.assets_dir, "logo_certificado_jcc.jpg")
        self.watermark_path = os.path.join(self.assets_dir, "watermark_certificado_jcc.jpg")
        self.firma_path = os.path.join(self.assets_dir, "firma_directora_certificado.jpg")

    @staticmethod
    def _decode_firma_image(firma_raw: Any) -> Optional[ImageReader]:
        """Decodifica una firma en base64 o bytes normalizando transparencia (P+tRNS, LA, RGBA) a PNG RGBA para ReportLab."""
        if not firma_raw:
            return None
        try:
            raw_bytes: Optional[bytes] = None
            if isinstance(firma_raw, bytes):
                raw_bytes = firma_raw
            elif isinstance(firma_raw, str):
                s = firma_raw.strip()
                if "," in s:
                    s = s.split(",", 1)[1]
                raw_bytes = base64.b64decode(s)
            if not raw_bytes:
                return None

            im = PILImage.open(io.BytesIO(raw_bytes)).convert("RGBA")
            out = io.BytesIO()
            im.save(out, format="PNG")
            out.seek(0)
            return ImageReader(out)
        except Exception as e:
            print(f"[CertificadoPdfService] Aviso decodificando firma dinámica: {e}")
            return None

    @staticmethod
    def _draw_justified_line(
        c: canvas.Canvas,
        text: str,
        x_left: float,
        x_right: float,
        y: float,
        font_name: str,
        font_size: float
    ):
        """Dibuja una línea de texto justificada exactamente entre x_left y x_right."""
        words = text.split()
        if len(words) <= 1:
            c.setFont(font_name, font_size)
            c.drawString(x_left, y, text)
            return

        total_words_width = sum(c.stringWidth(w, font_name, font_size) for w in words)
        available_space = (x_right - x_left) - total_words_width
        space_per_gap = available_space / (len(words) - 1)
        cur_x = x_left
        c.setFont(font_name, font_size)
        for w in words:
            c.drawString(cur_x, y, w)
            cur_x += c.stringWidth(w, font_name, font_size) + space_per_gap

    @staticmethod
    def _parse_date_only(fecha_val: Any) -> Optional[date]:
        """Parsea una fecha en formatos comunes y retorna date, o None si no es válida."""
        if isinstance(fecha_val, datetime):
            return fecha_val.date()
        if isinstance(fecha_val, date):
            return fecha_val

        fecha_str = str(fecha_val or "").strip()
        if not fecha_str:
            return None

        fecha_token = fecha_str.split("T")[0].split()[0]
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
            try:
                return datetime.strptime(fecha_token, fmt).date()
            except Exception:
                continue
        return None

    @classmethod
    def _requiere_aviso_actualizacion(
        cls,
        fecha_actualizacion_val: Any,
        fecha_actual: Optional[date] = None,
    ) -> bool:
        """
        Regla de negocio – Validación de actualización anual de datos:
        - Del 1 de enero al 1 de marzo (inclusive): se acepta actualización del año
          inmediatamente anterior o del año en curso (anio_minimo = anio_actual - 1).
        - Del 2 de marzo al 31 de diciembre: se exige actualización del año en curso
          (anio_minimo = anio_actual).
        Retorna True cuando anio(CON_FECHA_ACTUALIZACION / SOC_FECHA_ACTUALIZACION) < anio_minimo.
        """
        fecha_act = cls._parse_date_only(fecha_actualizacion_val)
        if not fecha_act:
            return False

        hoy = fecha_actual or date.today()
        anio_actual = hoy.year
        fecha_limite = date(anio_actual, 3, 1)
        anio_minimo = (anio_actual - 1) if hoy <= fecha_limite else anio_actual

        return fecha_act.year < anio_minimo

    def _parse_fecha(self, fecha_val: Any) -> tuple[int, str, int]:
        """Parsea fecha y retorna (dia, mes_nombre, anio)."""
        if isinstance(fecha_val, (datetime, date)):
            d, m, y = fecha_val.day, fecha_val.month, fecha_val.year
            return d, self.MESES_ES[m - 1], y

        fecha_str = str(fecha_val or "").strip()
        if not fecha_str:
            hoy = date.today()
            return hoy.day, self.MESES_ES[hoy.month - 1], hoy.year

        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                dt = datetime.strptime(fecha_str.split("T")[0].split()[0], fmt.split()[0])
                return dt.day, self.MESES_ES[dt.month - 1], dt.year
            except Exception:
                continue

        hoy = date.today()
        return hoy.day, self.MESES_ES[hoy.month - 1], hoy.year

    def generar_pdf(self, cert_data: Dict[str, Any]) -> bytes:
        """
        Genera el flujo binario del PDF para un certificado con la diagramación
        exacta requerida por la UAE Junta Central de Contadores.
        """
        # 1. Normalización de campos
        tipo = str(cert_data.get("tipo") or cert_data.get("type") or "contador").lower()
        is_contador = (tipo == "contador")
        
        n_cert = str(
            cert_data.get("N_CERTIFICADO") or
            cert_data.get("certificateNumber") or
            cert_data.get("n_certificado") or
            "0000000000"
        ).strip().upper()

        detalles = cert_data.get("Detalles") or cert_data.get("payload_detalles") or {}

        # Nombre titular
        if is_contador:
            nombres = detalles.get("CON_NOMBRES") or ""
            ap1 = detalles.get("CON_APELLIDO1") or ""
            ap2 = detalles.get("CON_APELLIDO2") or ""
            nombre_titular = f"{nombres} {ap1} {ap2}".strip()
            if not nombre_titular:
                nombre_titular = cert_data.get("nombre_titular") or cert_data.get("holder") or ""
        else:
            nombre_titular = detalles.get("SOC_RAZON_SOCIAL") or cert_data.get("nombre_titular") or cert_data.get("holder") or ""

        nombre_titular = nombre_titular.strip().upper()

        # Documento
        documento = str(
            detalles.get("CON_NRO_DOCUMENTO") or
            detalles.get("SOC_NIT") or
            cert_data.get("documento") or
            cert_data.get("identifier") or
            ""
        ).strip()

        # Tipo de documento
        tdoc_raw = str(detalles.get("TDOC_CODIGO") or "CC").strip().upper()
        if "EXTRANJER" in tdoc_raw or tdoc_raw in ("CE", "C.E."):
            tipo_doc_desc = "CÉDULA DE EXTRANJERÍA"
        elif tdoc_raw == "PPT" or "PPT" in tdoc_raw:
            tipo_doc_desc = "PPT"
        elif "CC" in tdoc_raw or "CEDULA" in tdoc_raw or "CÉDULA" in tdoc_raw:
            tipo_doc_desc = "CÉDULA DE CIUDADANÍA"
        elif "NIT" in tdoc_raw:
            tipo_doc_desc = "NIT"
        elif "PAS" in tdoc_raw:
            tipo_doc_desc = "PASAPORTE"
        else:
            tipo_doc_desc = tdoc_raw

        # Municipio y departamento
        mun = (
            detalles.get("MUNICIPIO_DOCUMENTO") or
            detalles.get("MUNICIPIO") or
            cert_data.get("documentMunicipality") or
            cert_data.get("municipality") or
            "BOGOTÁ D.C."
        ).strip().upper()

        depto = (
            detalles.get("DEPARTAMENTO_DOCUMENTO") or
            detalles.get("DEPARTAMENTO") or
            cert_data.get("documentDepartment") or
            cert_data.get("department") or
            "BOGOTÁ D.C."
        ).strip().upper()

        # Tarjeta profesional o registro de sociedad
        tarjeta = str(
            detalles.get("CON_NRO_TARJETA") or
            cert_data.get("professionalCard") or
            ""
        ).strip()
        if tarjeta and not tarjeta.endswith("-T") and not tarjeta.endswith("-P"):
            tipo_tarjeta = str(detalles.get("CON_TIPO_TARJETA") or "T").upper()
            tarjeta = f"{tarjeta}-{tipo_tarjeta}"

        soc_codigo = str(
            detalles.get("SOC_CODIGO") or
            cert_data.get("companyCode") or
            ""
        ).strip()

        rep_legal = str(
            detalles.get("SOC_REPRESENTANTE_LEGAL") or
            cert_data.get("legalRepresentative") or
            ""
        ).strip().upper()

        soc_tipo_entidad_raw = str(
            detalles.get("SOC_TIPO_ENTIDAD") or
            cert_data.get("SOC_TIPO_ENTIDAD") or
            ""
        ).strip().upper()
        if soc_tipo_entidad_raw == "S":
            soc_tipo_entidad_desc = "SOCIEDAD DE CONTADORES"
        elif soc_tipo_entidad_raw == "J":
            soc_tipo_entidad_desc = "PERSONA JURÍDICA"
        else:
            soc_tipo_entidad_desc = soc_tipo_entidad_raw

        soc_num_res = str(
            detalles.get("SOC_NUM_RES") or
            cert_data.get("SOC_NUM_RES") or
            ""
        ).strip()

        soc_fecha_res_raw = (
            detalles.get("SOC_FECHA_RES") or
            cert_data.get("SOC_FECHA_RES")
        )
        soc_fecha_res_date = self._parse_date_only(soc_fecha_res_raw)
        if soc_fecha_res_date:
            soc_fecha_res_fmt = soc_fecha_res_date.strftime("%d/%m/%Y")
        else:
            soc_fecha_res_fmt = str(soc_fecha_res_raw or "").strip()

        historia_raw = str(cert_data.get("historia") or "").strip()
        if historia_raw.isdigit() and int(historia_raw) > 0:
            historia_text = f"y desde los últimos {int(historia_raw)} años"
        else:
            historia_text = "y desde la fecha de Inscripción"

        # Destinatario
        dirigido = str(cert_data.get("dirigido") or "QUIEN INTERESE").strip().upper()

        # Antecedentes
        antecedentes = (
            detalles.get("ANTECEDENTES") or
            cert_data.get("antecedents") or
            []
        )

        # Fecha de actualización de registro (contadores y sociedades)
        if is_contador:
            fecha_actualizacion_raw = (
                detalles.get("CON_FECHA_ACTUALIZACION") or
                cert_data.get("CON_FECHA_ACTUALIZACION") or
                cert_data.get("updatedAt")
            )
        else:
            fecha_actualizacion_raw = (
                detalles.get("SOC_FECHA_ACTUALIZACION") or
                cert_data.get("SOC_FECHA_ACTUALIZACION") or
                cert_data.get("updatedAt")
            )
        mostrar_aviso_actualizacion = self._requiere_aviso_actualizacion(fecha_actualizacion_raw)

        # Fecha de expedición
        fecha_raw = (
            cert_data.get("fechaGeneracion") or
            cert_data.get("fecha_generacion") or
            cert_data.get("generatedAt") or
            date.today()
        )
        dia, mes_nombre, anio = self._parse_fecha(fecha_raw)

        # Ciudad de expedición
        ciudad_exp = "BOGOTA"

        # -------------------------------------------------------------
        # CONSTRUCCIÓN DEL DOCUMENTO PDF EN REPORTLAB
        # -------------------------------------------------------------
        buffer = io.BytesIO()
        c = canvas.Canvas(buffer, pagesize=letter)
        w_page, h_page = letter  # 612 x 792 pt
        x_left = 85.039          # Margen izquierdo estándar (30 mm)
        x_right = 526.961        # Margen derecho estándar
        width_body = x_right - x_left  # 441.922 pt

        # 1. Marca de Agua Oficial Centrada (Fondo)
        if os.path.exists(self.watermark_path):
            c.saveState()
            clip = c.beginPath()
            clip.rect(x_left, 113.066, width_body, 566.831 - 113.066)
            c.clipPath(clip, stroke=0, fill=0)
            c.drawImage(self.watermark_path, x_left, -15.169, width=450.0, height=582.0, mask="auto")
            c.restoreState()

        # 2. Logotipo Superior UAE Junta Central de Contadores
        if os.path.exists(self.logo_path):
            c.drawImage(self.logo_path, 148.704, 657.773, width=311.811, height=76.535, mask="auto")

        # 3. Encabezado "Certificado No:"
        c.setFont("Helvetica", 10)
        c.setFillColor(colors.black)
        c.drawCentredString(306.0, 620.247, "Certificado No:")

        # 4. Círculos de Seguridad con los Dígitos del Certificado
        n_chars = len(n_cert)
        step = 22.78
        badge_w = 20.0
        total_w = (n_chars - 1) * step + badge_w
        start_x = 306.0 - (total_w / 2.0)
        y_badge_base = 596.177

        for i, char in enumerate(n_cert):
            bx = start_x + (i * step)
            cx = bx + 10.0
            cy = y_badge_base + 10.0

            # Círculo exterior con borde azul acero
            c.setStrokeColor(colors.HexColor("#8EAFDF"))
            c.setFillColor(colors.HexColor("#F4F8FD"))
            c.setLineWidth(1.0)
            c.circle(cx, cy, 10.0, stroke=1, fill=1)

            # Anillo concéntrico interior suave
            c.setStrokeColor(colors.HexColor("#BFD5F5"))
            c.setLineWidth(0.6)
            c.circle(cx, cy, 8.4, stroke=1, fill=0)

            # Carácter centrado en azul marino oficial
            c.setFont("Helvetica-Bold", 10)
            c.setFillColor(colors.HexColor("#0B2554"))
            c.drawCentredString(cx, cy - 3.5, char)

        # 5. Textos Institucionales Centrados
        c.setFont("Helvetica-Bold", 10)
        c.setFillColor(colors.black)
        c.drawCentredString(306.0, 558.651, "LA REPUBLICA DE COLOMBIA")
        c.drawCentredString(306.0, 538.898, "MINISTERIO DE COMERCIO, INDUSTRIA Y TURISMO")
        c.drawCentredString(306.0, 519.145, "UNIDAD ADMINISTRATIVA ESPECIAL")
        c.drawCentredString(306.0, 499.392, "JUNTA CENTRAL DE CONTADORES")
        c.drawCentredString(306.0, 473.969, "CERTIFICA A:")

        c.setFont("Helvetica", 10)
        c.drawCentredString(306.0, 462.719, dirigido)

        # 6. Párrafo Principal de Certificación (Justificado)
        style_body = ParagraphStyle(
            "CertBody",
            fontName="Helvetica",
            fontSize=10,
            leading=11.25,
            alignment=TA_JUSTIFY,
            textColor=colors.black
        )

        if is_contador:
            p1_html = (
                f"Que el contador público <b>{nombre_titular}</b> identificado con "
                f"{tipo_doc_desc} No {documento} de {mun} ({depto}) "
                f"Y Tarjeta Profesional No {tarjeta} SI tiene vigente su inscripción en la "
                f"Junta Central de Contadores {historia_text}."
            )
        else:
            rep_text = (
                f", representada legalmente por el/la señor(a) {rep_legal},"
                if rep_legal
                else ","
            )
            tipo_entidad_text = f" como {soc_tipo_entidad_desc}" if soc_tipo_entidad_desc else ""
            if soc_num_res and soc_fecha_res_fmt:
                res_text = f" según consta en la Resolución No {soc_num_res} de {soc_fecha_res_fmt}"
            elif soc_num_res:
                res_text = f" según consta en la Resolución No {soc_num_res}"
            elif soc_fecha_res_fmt:
                res_text = f" según consta en la Resolución de {soc_fecha_res_fmt}"
            else:
                res_text = ""

            p1_html = (
                f"Que <b>{nombre_titular}</b> con NIT: {documento} "
                f"y Tarjeta de Registro No {soc_codigo}{rep_text} "
                f"SI tiene vigente su inscripción en la Junta Central de Contadores"
                f"{tipo_entidad_text}{res_text} {historia_text}."
            )

        p1 = Paragraph(p1_html, style_body)
        w1, h1 = p1.wrap(width_body, 120)
        y_p1_bottom = 434.37 - h1
        p1.drawOn(c, x_left, y_p1_bottom)

        # 7. Bloque de Antecedentes Disciplinarios
        y_ant_l1 = min(375.200, y_p1_bottom - 22.0)
        if not antecedentes:
            # 3 renglones protegidos con asteriscos para evitar adiciones fraudulentas
            ast_l1 = "NO REGISTRA ANTECEDENTES DISCIPLINARIOS " + " ".join(["*"] * 30)
            ast_l2 = " ".join(["*"] * 66)
            ast_l3 = " ".join(["*"] * 66)

            self._draw_justified_line(c, ast_l1, x_left, x_right, y_ant_l1, "Helvetica-Bold", 10)
            self._draw_justified_line(c, ast_l2, x_left, x_right, y_ant_l1 - 11.25, "Helvetica-Bold", 10)
            self._draw_justified_line(c, ast_l3, x_left, x_right, y_ant_l1 - 22.50, "Helvetica-Bold", 10)
            y_ant_bottom = y_ant_l1 - 22.50
        else:
            # En caso de registrar sanciones disciplinarias
            mapa_sanciones = {
                "S": "SUSPENSIÓN",
                "C": "CANCELACIÓN",
                "A": "AMONESTACIÓN",
                "M": "MULTA"
            }
            
            ast_header = "REGISTRA LOS SIGUIENTES ANTECEDENTES DISCIPLINARIOS: " + " ".join(["*"] * 10)
            self._draw_justified_line(c, ast_header, x_left, x_right, y_ant_l1, "Helvetica-Bold", 10)
            
            sanciones_textos = []
            for item in antecedentes:
                stipo_raw = str(item.get("SAN_TIPO") or item.get("sanctionType") or "Sanción").strip()
                stipo = mapa_sanciones.get(stipo_raw.upper(), stipo_raw.upper())
                
                sres = str(item.get("SAN_RESOLUCION") or item.get("resolutionNumber") or "").strip()
                sfres = str(item.get("SAN_FECHA_RESOLUCION") or item.get("resolutionDate") or "").split()[0]
                sfej = str(item.get("SAN_FECHA_EJECUTORIA") or item.get("enforcementDate") or "").split()[0]
                smeses = item.get("SAN_MESES") or item.get("durationMonths")
                
                txt = f"• <b>Sanción:</b> {stipo}"
                if sres:
                    txt += f" según Resolución No <b>{sres}</b>"
                if sfres:
                    txt += f" del {sfres}"
                if sfej:
                    txt += f", ejecutoria {sfej}"
                if smeses:
                    txt += f", con duración de {smeses} meses"
                txt += "."
                sanciones_textos.append(txt)

            p_ant = Paragraph("<br/>".join(sanciones_textos), style_body)
            w_ant, h_ant = p_ant.wrap(width_body, 60)
            y_ant_bottom = (y_ant_l1 - 10.2) - h_ant
            p_ant.drawOn(c, x_left, y_ant_bottom)

        # 7b. Aviso de incumplimiento de obligación anual de actualización de datos
        y_p3_top = 313.0
        if mostrar_aviso_actualizacion:
            texto_aviso = (
                "EL CONTADOR PÚBLICO NO HA CUMPLIDO CON LA OBLIGACIÓN ANUAL DE ACTUALIZAR LOS DATOS REGISTRADOS."
                if is_contador
                else "LA ENTIDAD PRESTADORA DE SERVICIOS CONTABLES NO HA CUMPLIDO CON LA OBLIGACIÓN ANUAL DE ACTUALIZAR LOS DATOS"
            )
            p_aviso = Paragraph(texto_aviso, style_body)
            w_aviso, h_aviso = p_aviso.wrap(width_body, 40)
            y_aviso_top = min(342.0, y_ant_bottom - 10.0)
            p_aviso.drawOn(c, x_left, y_aviso_top - h_aviso)
            y_p3_top = min(307.0, y_aviso_top - h_aviso - 10.0)

        # 8. Fecha y Vigencia
        p3_html = (
            f"Dado en {ciudad_exp} a los {dia} días del mes de {mes_nombre} de {anio} "
            f"con vigencia de (3) Meses, contados a partir de la fecha de su expedición."
        )
        p3 = Paragraph(p3_html, style_body)
        w3, h3 = p3.wrap(width_body, 80)
        p3.drawOn(c, x_left, y_p3_top - h3)

        # 9 y 10. Bloque Dinámico de Firma Oficial, Nombre y Cargo
        nombre_director = str(
            cert_data.get("nombre_director") or
            detalles.get("NOMBRE_DIRECTOR") or
            "SANDRA MILENA BARRIOS PULIDO"
        ).strip().upper()

        cargo_director = str(
            cert_data.get("cargo_director") or
            detalles.get("CARGO_DIRECTOR") or
            "DIRECTOR GENERAL"
        ).strip().upper()

        firma_custom_raw = cert_data.get("firma_director") or detalles.get("FIRMA_DIRECTOR")
        firma_img = self._decode_firma_image(firma_custom_raw)

        if firma_img:
            # Caso A: Firma cargada dinámicamente desde base de datos / branding institucional
            c.drawImage(firma_img, 245.082, 236.0, width=119.055, height=48.0, mask="auto")
            c.setFont("Helvetica-Bold", 10)
            c.setFillColor(colors.black)
            c.drawCentredString(306.0, 226.0, nombre_director)
            c.drawCentredString(306.0, 214.905, cargo_director)
        elif nombre_director and nombre_director != "SANDRA MILENA BARRIOS PULIDO":
            # Caso B: Nuevo director configurado pero usando la silueta de firma institucional
            firma_transparente = os.path.join(self.assets_dir, "firma_directora.png")
            img_firma = firma_transparente if os.path.exists(firma_transparente) else self.firma_path
            if os.path.exists(img_firma):
                c.drawImage(img_firma, 245.082, 236.0, width=119.055, height=45.0, mask="auto")
            c.setFont("Helvetica-Bold", 10)
            c.setFillColor(colors.black)
            c.drawCentredString(306.0, 226.0, nombre_director)
            c.drawCentredString(306.0, 214.905, cargo_director)
        else:
            # Caso C: Configuración oficial de referencia JCC (Sandra Milena Barrios Pulido)
            if os.path.exists(self.firma_path):
                c.drawImage(self.firma_path, 245.082, 224.085, width=119.055, height=48.188, mask="auto")
            c.setFont("Helvetica-Bold", 10)
            c.setFillColor(colors.black)
            c.drawCentredString(306.0, 214.905, cargo_director)

        # 11. Validez Legal Digital y Mecanismo de Verificación (Centrado en página, con margen seguro ante QR)
        qr_url = str(cert_data.get("qr_url") or "").strip()
        if not qr_url:
            token_verif = str(cert_data.get("token_verificacion") or "").strip()
            if token_verif:
                qr_url = f"{get_public_cert_verify_url_cached().rstrip('/')}/{token_verif}"

        legal_center_x = 306.0
        c.setFillColor(colors.black)
        c.setFont("Helvetica", 8.2)
        c.drawCentredString(legal_center_x, 177.0, "ESTE CERTIFICADO DIGITAL TIENE PLENA VALIDEZ DE CONFORMIDAD")
        c.drawCentredString(legal_center_x, 166.0, "CON LO ESTABLECIDO EN EL ARTICULO 2 DE LA LEY 527 DE 1999,")
        c.drawCentredString(legal_center_x, 155.0, "DECRETO UNICO REGLAMENTARIO 1074 DE 2015 Y ARTICULO 6")
        c.drawCentredString(legal_center_x, 144.0, "PARAGRAFO 3 DE LA LEY 962 DEL 2005")

        # 12. Mecanismo de Verificación y Consulta
        c.setFont("Helvetica", 8.0)
        c.drawCentredString(legal_center_x, 124.0, "Para confirmar los datos y veracidad de este certificado,")
        c.drawCentredString(legal_center_x, 113.0, "consulte directamente en www.jcc.gov.co o escaneando el código QR.")

        # 13. Código QR de Verificación Pública (columna inferior derecha con línea divisoria vertical)
        if qr_url:
            self._draw_qr_verificacion(c, qr_url)

        c.save()
        return buffer.getvalue()

    @staticmethod
    def _draw_qr_verificacion(c: canvas.Canvas, qr_url: str) -> None:
        """
        Dibuja el bloque de código QR en la esquina inferior derecha alineado con el bloque
        de validez legal (fiel al diseño oficial Certificado_QR), con línea vertical divisoria
        y leyenda oficial «Escanee para verificar el certificado».
        """
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=2,
        )
        qr.add_data(qr_url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#0B2554", back_color="#FFFFFF").convert("RGB")

        qr_buf = io.BytesIO()
        img.save(qr_buf, format="PNG")
        qr_buf.seek(0)
        qr_reader = ImageReader(qr_buf)

        box_x = 468.0
        box_y = 64.0
        box_w = 120.0
        box_h = 132.0
        center_x = box_x + (box_w / 2.0)

        c.saveState()
        # Línea vertical divisoria a la izquierda del bloque QR
        sep_x = box_x - 8.0
        c.setStrokeColor(colors.HexColor("#1E3A6D"))
        c.setLineWidth(0.85)
        c.line(sep_x, box_y + 2.0, sep_x, box_y + box_h - 2.0)

        # Marco blanco redondeado con borde azul institucional
        c.setFillColor(colors.white)
        c.setStrokeColor(colors.HexColor("#1E3A6D"))
        c.setLineWidth(0.95)
        c.roundRect(box_x, box_y, box_w, box_h, 6.0, stroke=1, fill=1)

        # Imagen QR grande y nítida centrada en la parte superior del recuadro
        qr_size = 100.0
        qr_x = box_x + (box_w - qr_size) / 2.0
        qr_y = box_y + 25.0
        c.drawImage(qr_reader, qr_x, qr_y, width=qr_size, height=qr_size, preserveAspectRatio=True, mask="auto")

        # Leyenda oficial debajo del QR
        c.setFillColor(colors.HexColor("#0B2554"))
        c.setFont("Helvetica-Bold", 6.8)
        c.drawCentredString(center_x, 79.0, "ESCANEE PARA VERIFICAR")
        c.setFont("Helvetica", 6.6)
        c.drawCentredString(center_x, 70.0, "EL CERTIFICADO")
        c.restoreState()

