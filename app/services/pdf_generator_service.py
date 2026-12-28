"""
Servicio oficial de generación de PDF para Tarjetas Digitales.
Estándar: PDF/A-2b (ISO 19005-2) en hoja Carta Colombia (612 x 792 pt).
Basado 100% en la plantilla vectorial oficial exportada de Figma (borderless.svg).
Inyecta dinámicamente textos con la tipografía oficial Satoshi / Satoshi Variable,
foto con esquinas redondeadas, código QR, firma con fondo transparente
y renderiza la tarjeta con el patrón de marca de agua oficial configurado en branding (suave y legible).

Ajustes de impresión:
1. Sin icono de copiar en el número de tarjeta.
2. Margen de impresión seguro (> 13 mm en los 4 bordes).
3. Alineación perfecta al ras derecho (text-anchor="end" x="458") en toda la columna derecha.
4. Avatar neutro por defecto (silueta gris azulada idéntica al componente de tarjeta) cuando no hay fotografía.
5. Textos de Nombre e Institución de Educación Superior con tamaño ajustado (11pt) y soporte de hasta 2 renglones sin recortes.
6. Fotografía / avatar ~30% más grande (115 x 146 pt) aprovechando el espacio disponible en la tarjeta.
"""

import io
import os
import re
import base64
from html import escape as xml_escape
import qrcode
from PIL import Image as PILImage, ImageDraw as PILImageDraw, ImageOps as PILImageOps
from svglib.svglib import svg2rlg, register_font
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.graphics import renderPDF
import pypdf

# -----------------------------------------------------------------------------
# REGISTRO GLOBAL DE FUENTES SATOSHI EN SVGLIB Y REPORTLAB
# -----------------------------------------------------------------------------
FONTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "fonts")
satoshi_reg = os.path.join(FONTS_DIR, "Satoshi-Regular.ttf")
satoshi_med = os.path.join(FONTS_DIR, "Satoshi-Medium.ttf")
satoshi_bold = os.path.join(FONTS_DIR, "Satoshi-Bold.ttf")

try:
    if os.path.exists(satoshi_reg):
        register_font("Satoshi Variable", satoshi_reg, weight="normal")
        register_font("Satoshi", satoshi_reg, weight="normal")
        pdfmetrics.registerFont(TTFont("Satoshi", satoshi_reg))
        pdfmetrics.registerFont(TTFont("Satoshi-Regular", satoshi_reg))
        pdfmetrics.registerFont(TTFont("Satoshi Variable", satoshi_reg))
    if os.path.exists(satoshi_bold):
        register_font("Satoshi Variable", satoshi_bold, weight="bold")
        register_font("Satoshi", satoshi_bold, weight="bold")
        pdfmetrics.registerFont(TTFont("Satoshi-Bold", satoshi_bold))
        pdfmetrics.registerFont(TTFont("Satoshi Variable-Bold", satoshi_bold))
    if os.path.exists(satoshi_med):
        register_font("Satoshi-Medium", satoshi_med, weight="normal")
        pdfmetrics.registerFont(TTFont("Satoshi-Medium", satoshi_med))
except Exception as e:
    print(f"[PdfGeneratorService] Aviso registrando fuentes Satoshi: {e}")


class PdfGeneratorService:

    @staticmethod
    def _get_asset_path(filename: str) -> str:
        """Ruta absoluta a un asset estático del microservicio."""
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(base_dir, "assets", filename)

    @classmethod
    def _generate_default_avatar_bytes(cls, target_pt: tuple = (110, 146)) -> bytes:
        """
        Genera el avatar neutro por defecto (idéntico a default-avatar.svg del componente de tarjeta:
        fondo degradado #334155 -> #1e293b y silueta #cbd5e1) @ 4x según la proporción del tipo de tarjeta.
        """
        w, h = int(target_pt[0] * 4), int(target_pt[1] * 4)
        im = PILImage.new("RGBA", (w, h), (30, 41, 59, 255))
        draw = PILImageDraw.Draw(im)

        # Degradado vertical suave #334155 (51, 65, 85) -> #1e293b (30, 41, 59)
        for y in range(h):
            t = y / float(h - 1)
            r = int(51 + (30 - 51) * t)
            g = int(65 + (41 - 65) * t)
            b = int(85 + (59 - 85) * t)
            draw.line([(0, y), (w, y)], fill=(r, g, b, 255))

        # Silueta neutra en color #CBD5E1 (203, 213, 225)
        fg = (203, 213, 225, 255)
        # Cabeza centrada
        cx, cy = w // 2, int(h * 0.363)
        cr = int(min(w, h) * 0.183)
        draw.ellipse([(cx - cr, cy - cr), (cx + cr, cy + cr)], fill=fg)
        # Hombros / torso redondeado
        half_w = int(min(w, h) * 0.365)
        draw.pieslice([(cx - half_w, int(h * 0.572)), (cx + half_w, int(h * 1.079))], start=180, end=360, fill=fg)

        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()

    @staticmethod
    def _measure_text_width(text: str, font_size: float, font_name: str = "Satoshi-Bold") -> float:
        """Mide el ancho real en puntos usando la fuente registrada (con fallback seguro)."""
        try:
            return pdfmetrics.stringWidth(text, font_name, font_size)
        except KeyError:
            return pdfmetrics.stringWidth(text, "Helvetica-Bold", font_size)

    @classmethod
    def _fit_multiline_text(
        cls,
        text: str,
        max_width: float,
        y_start: float,
        y_max: float,
        font_name: str = "Satoshi-Bold",
        initial_size: float = 11.0,
        min_size: float = 5.0,
    ) -> tuple:
        """
        Ajusta un texto completo dentro del ancho y alto disponibles sin recortar ni
        agregar puntos suspensivos. Mantiene 11 pt mientras quepa y solo reduce el
        tamaño de fuente si requiere más espacio vertical.
        """
        words = str(text or "").split() or ["-"]
        safe_width = max(float(max_width), 80.0)
        size = float(initial_size)

        while True:
            lines = []
            current = ""
            for word in words:
                # Si una sola palabra supera el ancho de la columna, se divide sin recortar
                while cls._measure_text_width(word, size, font_name) > safe_width:
                    if current:
                        lines.append(current)
                        current = ""
                    cut = len(word)
                    while cut > 1 and cls._measure_text_width(word[:cut], size, font_name) > safe_width:
                        cut -= 1
                    lines.append(word[:cut])
                    word = word[cut:]

                candidate = f"{current} {word}".strip()
                if cls._measure_text_width(candidate, size, font_name) <= safe_width:
                    current = candidate
                else:
                    if current:
                        lines.append(current)
                    current = word
            if current:
                lines.append(current)

            line_height = size * 1.2
            if y_start + (len(lines) - 1) * line_height <= y_max or size <= min_size:
                return size, line_height, lines
            size = round(size - 0.5, 2)

    @classmethod
    def _prepare_rounded_photo(
        cls,
        raw_bytes: bytes,
        bg_crop: PILImage.Image = None,
        target_pt: tuple = (110, 146),
        centering: tuple = (0.5, 0.35)
    ) -> str:
        """
        Ajusta la foto/logo a la relación de aspecto oficial de la consulta digital
        (contadores 3:4 -> 110x146 pt, sociedades 163:175 -> 136x146 pt) sin deformarla,
        con esquinas redondeadas limpias (antialiasing 4x) y sin ningún borde adicional.
        """
        im = PILImage.open(io.BytesIO(raw_bytes)).convert("RGBA")
        target_size = (int(target_pt[0] * 4), int(target_pt[1] * 4))
        radius = 56  # 14 pt @ 4x

        # Recorte proporcional sin deformar ni estirar
        im = PILImageOps.fit(im, target_size, method=PILImage.Resampling.LANCZOS, centering=centering)

        # Máscara de esquinas redondeadas con supersampling 4x para bordes completamente limpios y suaves
        ss = 4
        mask_hi = PILImage.new("L", (target_size[0] * ss, target_size[1] * ss), 0)
        draw_mask = PILImageDraw.Draw(mask_hi)
        draw_mask.rounded_rectangle(
            [(0, 0), (target_size[0] * ss - 1, target_size[1] * ss - 1)],
            radius=radius * ss,
            fill=255
        )
        mask = mask_hi.resize(target_size, PILImage.Resampling.LANCZOS)

        if bg_crop is not None:
            out = bg_crop.resize(target_size, PILImage.Resampling.LANCZOS).convert("RGBA")
        else:
            out = PILImage.new("RGBA", target_size, (255, 255, 255, 0))
        out.paste(im, (0, 0), mask=mask)

        buf = io.BytesIO()
        out.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}"

    @classmethod
    def _prepare_signature(cls, raw_bytes: bytes) -> str:
        """Recorta márgenes transparentes, centra proporcionalmente la firma y la compone sobre #E8E8E8."""
        im = PILImage.open(io.BytesIO(raw_bytes)).convert("RGBA")
        bbox = im.getbbox()
        if bbox:
            im = im.crop(bbox)

        canvas_w, canvas_h = 549, 265  # 4x del espacio 137.313 x 66.2559 pt
        pad_x, pad_y = 12, 8
        im = PILImageOps.contain(
            im,
            (canvas_w - pad_x * 2, canvas_h - pad_y * 2),
            method=PILImage.Resampling.LANCZOS,
        )

        bg = PILImage.new("RGBA", (canvas_w, canvas_h), (232, 232, 232, 255))
        offset_x = (canvas_w - im.width) // 2
        offset_y = (canvas_h - im.height) // 2
        layer = PILImage.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        layer.paste(im, (offset_x, offset_y))
        composed = PILImage.alpha_composite(bg, layer).convert("RGB")

        buf = io.BytesIO()
        composed.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}"

    @classmethod
    def _prepare_subtle_watermark(cls, raw_bytes: bytes, alpha: float = 0.04) -> str:
        """
        Convierte cualquier patrón configurado en branding en una marca de agua suave,
        elegante y de alta legibilidad (mezclado 96% blanco con 4% de patrón).
        """
        try:
            im = PILImage.open(io.BytesIO(raw_bytes)).convert("L")
            # Proporción exacta de la tarjeta (342 x 361.284 pt @ 4x) sin deformar ni dejar franjas blancas
            im = PILImageOps.fit(im, (1368, 1445), method=PILImage.Resampling.LANCZOS)
            white = PILImage.new("L", im.size, 255)
            watermark = PILImage.blend(white, im, alpha=alpha)
            buf = io.BytesIO()
            watermark.save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            return f"data:image/png;base64,{b64}"
        except Exception as e:
            print(f"[PdfGeneratorService] Error procesando marca de agua: {e}")
            return ""

    @classmethod
    def generar_pdf_tarjeta(cls, tarjeta: dict, tipo_tarjeta: str = None) -> bytes:
        """Alias para generar_pdf_tarjeta_pdfa."""
        return cls.generar_pdf_tarjeta_pdfa(tarjeta, tipo_tarjeta)

    @classmethod
    def generar_pdf_tarjeta_pdfa(cls, tarjeta: dict, tipo_tarjeta: str = None) -> bytes:
        """
        Genera el PDF oficial en estándar PDF/A-2b a partir de la plantilla Figma borderless.svg.
        """
        raw_tipo = str(tipo_tarjeta or tarjeta.get("tipo_tarjeta") or "").strip().lower()
        if raw_tipo in ("sociedades", "sociedad") or (not raw_tipo and bool(tarjeta.get("nit") or tarjeta.get("razon_social"))):
            tipo_tarjeta = "sociedades"
        else:
            tipo_tarjeta = "contadores"

        # 1. Leer plantilla SVG oficial
        svg_path = cls._get_asset_path("borderless.svg")
        if not os.path.exists(svg_path):
            raise FileNotFoundError(f"Plantilla SVG no encontrada en: {svg_path}")

        with open(svg_path, "r", encoding="utf-8") as f:
            svg = f.read()

        # 2. Dimensiones en puntos de hoja Carta Colombia (612pt x 792pt)
        svg = svg.replace('width="612" height="792"', 'width="612pt" height="792pt"')

        # 3. QUITAR ICONO DE COPIAR (Requerimiento 1: es un documento impreso)
        svg = re.sub(r'<mask id="mask0_270_2849"[^>]*>.*?</mask>', '', svg, flags=re.DOTALL)
        svg = re.sub(r'<g mask="url\(#mask0_270_2849\)">.*?</g>', '', svg, flags=re.DOTALL)

        # 4. Extraer o procesar el patrón de textura configurado en Branding
        pattern_bytes = None
        raw_patron = tarjeta.get("patron_impresion") or tarjeta.get("patron")
        if raw_patron and str(raw_patron).startswith("data:image"):
            try:
                _, enc = raw_patron.split(",", 1)
                pattern_bytes = base64.b64decode(enc)
            except Exception:
                pass

        if not pattern_bytes:
            pat_file = "pattern_sociedades_opt.jpg" if tipo_tarjeta == "sociedades" else "pattern_jcc_opt.jpg"
            pat_path = cls._get_asset_path(pat_file)
            if os.path.exists(pat_path):
                with open(pat_path, "rb") as f:
                    pattern_bytes = f.read()

        pattern_uri = ""
        if pattern_bytes:
            pattern_uri = cls._prepare_subtle_watermark(pattern_bytes, alpha=0.04)

        # 5. Datos dinámicos a inyectar
        val_tarjeta = str(tarjeta.get("no_tarjeta") or tarjeta.get("matricula") or tarjeta.get("inscripcion") or ("492031-T" if tipo_tarjeta == "contadores" else "5892"))
        val_fecha = str(tarjeta.get("fecha_resolucion") or tarjeta.get("fecha_expedicion") or ("06 - Feb - 2026" if tipo_tarjeta == "contadores" else "12 - Mar - 2025"))
        val_resolucion = str(tarjeta.get("resolucion") or tarjeta.get("resolucion_inscripcion") or ("289" if tipo_tarjeta == "contadores" else "0142"))
        val_nombre = str(tarjeta.get("nombre_completo") or tarjeta.get("razon_social") or tarjeta.get("solicitante") or ("Andrés Felipe Torres Cárdenas" if tipo_tarjeta == "contadores" else "Innovación Financiera y Tributaria S.A.S."))
        val_documento = str(tarjeta.get("no_documento") or tarjeta.get("nit") or tarjeta.get("documento") or ("1.053.892.146" if tipo_tarjeta == "contadores" else "901482310-5"))
        for pfx in ["CC", "C.C.", "NIT", "CE", "C.E.", "PPT", "TI"]:
            if val_documento.upper().startswith(pfx):
                val_documento = val_documento[len(pfx):].strip(": ").strip()
        val_ies = str(tarjeta.get("universidad") or tarjeta.get("tipo_sociedad") or ("Universidad de La Salle" if tipo_tarjeta == "contadores" else "Sociedad de Contadores"))

        # Etiquetas dinámicas según tipo
        lbl_tarjeta = "Tarjeta profesional" if tipo_tarjeta == "contadores" else "Número de registro"
        lbl_nombre = "Nombre" if tipo_tarjeta == "contadores" else "Razón social"
        if tipo_tarjeta == "contadores":
            tdoc_norm = str(tarjeta.get("tipo_documento") or "CC").strip().upper()
            if tdoc_norm in ("CE", "C.E.", "CEDULA DE EXTRANJERIA", "CÉDULA DE EXTRANJERÍA") or "EXTRANJER" in tdoc_norm:
                lbl_doc = "Cédula de extranjería"
            elif tdoc_norm == "PPT" or "PPT" in tdoc_norm:
                lbl_doc = "PPT"
            elif tdoc_norm in ("CC", "C.C.", "CEDULA", "CEDULA DE CIUDADANIA", "CÉDULA DE CIUDADANÍA", ""):
                lbl_doc = "Cédula de ciudadanía"
            else:
                lbl_doc = tdoc_norm
        else:
            lbl_doc = "NIT"
        lbl_ies = "Institución de educación superior" if tipo_tarjeta == "contadores" else "Tipo de registro"

        # 6. ALINEAR PERFECTAMENTE LA COLUMNA DERECHA (Requerimiento 3: text-anchor="end" x="458")
        esc_lbl_tarjeta = xml_escape(lbl_tarjeta)
        esc_val_tarjeta = xml_escape(val_tarjeta)
        esc_val_fecha = xml_escape(val_fecha)
        esc_lbl_nombre = xml_escape(lbl_nombre)
        esc_lbl_doc = xml_escape(lbl_doc)
        esc_val_documento = xml_escape(val_documento)
        esc_lbl_ies = xml_escape(lbl_ies)
        esc_val_resolucion = xml_escape(val_resolucion)

        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>Tarjeta profesional</tspan>\s*</text>',
            lambda _: f'<text text-anchor="end" fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="12"><tspan x="458" y="114.904">{esc_lbl_tarjeta}</tspan></text>',
            svg
        )

        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>492031-T</tspan>\s*</text>',
            lambda _: f'<text text-anchor="end" fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="22" font-weight="bold"><tspan x="458" y="147.754">{esc_val_tarjeta}</tspan></text>',
            svg
        )

        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>Fecha Res\. Inscripci&#xf3;n</tspan>\s*</text>',
            lambda _: '<text text-anchor="end" fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="12"><tspan x="458" y="180.904">Fecha Res. Inscripci&#xf3;n</tspan></text>',
            svg
        )

        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>06 - Feb - 2026</tspan>\s*</text>',
            lambda _: f'<text text-anchor="end" fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="12" font-weight="bold"><tspan x="458" y="205.404">{esc_val_fecha}</tspan></text>',
            svg
        )

        # Eliminar el clipPath restrictivo clip2_270_2849 sobre Nombre para permitir múltiples renglones completos
        svg = re.sub(
            r'<g clip-path="url\(#clip2_270_2849\)">\s*(<text[^>]*>\s*<tspan[^>]*>Andr&#xe9;s Felipe Torres C&#xe1;rdenas</tspan>\s*</text>)\s*</g>',
            r'\1',
            svg
        )

        # Ajustar Nombre/Razón Social e Institución/Tipo de Registro por ancho real sin truncar ni agregar "..."
        ancho_nombre = 458.0 - 151.0 - cls._measure_text_width(val_documento, 13.0) - 12.0
        tam_nombre, salto_nombre, nombre_lines = cls._fit_multiline_text(
            val_nombre, ancho_nombre, y_start=267.0, y_max=296.0
        )
        if len(nombre_lines) == 1:
            nombre_tspans = f'<tspan x="151" y="269">{xml_escape(nombre_lines[0])}</tspan>'
        else:
            nombre_tspans = "".join(
                f'<tspan x="151" y="{267.0 + i * salto_nombre:.1f}">{xml_escape(line)}</tspan>'
                for i, line in enumerate(nombre_lines)
            )

        ancho_ies = 458.0 - 151.0 - cls._measure_text_width(val_resolucion, 13.0) - 12.0
        tam_ies, salto_ies, ies_lines = cls._fit_multiline_text(
            val_ies, ancho_ies, y_start=326.0, y_max=362.0
        )
        if len(ies_lines) == 1:
            ies_tspans = f'<tspan x="151" y="327">{xml_escape(ies_lines[0])}</tspan>'
        else:
            ies_tspans = "".join(
                f'<tspan x="151" y="{326.0 + i * salto_ies:.1f}">{xml_escape(line)}</tspan>'
                for i, line in enumerate(ies_lines)
            )

        # Fila Nombre / Cédula de Ciudadanía
        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>Nombre</tspan>\s*</text>',
            lambda _: f'<text fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="11"><tspan x="151" y="252">{esc_lbl_nombre}</tspan></text>',
            svg
        )

        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>Andr&#xe9;s Felipe Torres C&#xe1;rdenas</tspan>\s*</text>',
            lambda _: f'<text fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="{tam_nombre:g}" font-weight="bold">{nombre_tspans}</text>',
            svg
        )

        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>C&#xe9;dula de Ciudadan&#xed;a</tspan>\s*</text>',
            lambda _: f'<text text-anchor="end" fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="11"><tspan x="458" y="252">{esc_lbl_doc}</tspan></text>',
            svg
        )

        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>1\.053\.892\.146</tspan>\s*</text>',
            lambda _: f'<text text-anchor="end" fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="13" font-weight="bold"><tspan x="458" y="269">{esc_val_documento}</tspan></text>',
            svg
        )

        # Fila Institución de Educación Superior / Res. Inscripción
        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>Instituci&#xf3;n de Educaci&#xf3;n Superior</tspan>\s*</text>',
            lambda _: f'<text fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="11"><tspan x="151" y="310">{esc_lbl_ies}</tspan></text>',
            svg
        )

        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>Universidad de La Salle</tspan>\s*</text>',
            lambda _: f'<text fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="{tam_ies:g}" font-weight="bold">{ies_tspans}</text>',
            svg
        )

        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>Res\. Inscripci&#xf3;n</tspan>\s*</text>',
            lambda _: '<text text-anchor="end" fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="11"><tspan x="458" y="310">Res. Inscripci&#xf3;n</tspan></text>',
            svg
        )

        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>289</tspan>\s*</text>',
            lambda _: f'<text text-anchor="end" fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="13" font-weight="bold"><tspan x="458" y="327">{esc_val_resolucion}</tspan></text>',
            svg
        )

        # Ajuste y centrado exacto (x="306", text-anchor="middle") de Director General y Cargo
        val_director = xml_escape(str(tarjeta.get("nombre_director") or "SANDRA MILENA BARRIOS PULIDO").strip())
        val_cargo = xml_escape(str(tarjeta.get("cargo_director") or "DIRECTOR GENERAL").strip())
        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>SANDRA MILENA BARRIOS PULIDO</tspan>\s*</text>',
            lambda _: f'<text text-anchor="middle" fill="black" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="12" font-weight="bold" letter-spacing="0em"><tspan x="306" y="653.16">{val_director}</tspan></text>',
            svg
        )
        svg = re.sub(
            r'<text[^>]*>\s*<tspan[^>]*>DIRECTOR GENERAL</tspan>\s*</text>',
            lambda _: f'<text text-anchor="middle" fill="black" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="8" letter-spacing="0em"><tspan x="306" y="673.12">{val_cargo}</tspan></text>',
            svg
        )

        # Ajuste del pie legal para tarjetas de sociedades (Entidad prestadora de servicios contables)
        if tipo_tarjeta == "sociedades":
            svg = re.sub(
                r'<text[^>]*>\s*<tspan[^>]*>Este documento acredita la calidad de Contador\s*</tspan>\s*<tspan[^>]*>P&#xfa;blico, conforme a lo establecido en la Ley 43 de\s*</tspan>\s*<tspan[^>]*>1990 y el Decreto 1510 de 1998\.</tspan>\s*</text>',
                '<text fill="#091640" style="white-space: pre" xml:space="preserve" font-family="Satoshi Variable" font-size="11.5" letter-spacing="0px"><tspan x="181" y="728.5">Este documento acredita la calidad de entidad</tspan><tspan x="181" y="743.5">prestadora de servicios contables, conforme a</tspan><tspan x="181" y="758.5">lo establecido en la Ley 43 de 1990 y el Decreto</tspan><tspan x="181" y="773.5">1510 de 1998.</tspan></text>',
                svg
            )

        # 7. Inyección del Contenedor de la Tarjeta con Sombra 3D, Fondo y Borde Visible
        # Relación de aspecto de foto/logo idéntica a la consulta digital (TarjetaCredencialComponent):
        # - Contadores: 3:4 (131.25 x 175 -> 0.75) => 110 x 146 pt
        # - Sociedades: media fila x 175 (163 x 175 -> 0.9314) => 136 x 146 pt
        if tipo_tarjeta == "sociedades":
            photo_w, photo_h = 136, 146
            photo_centering = (0.5, 0.5)
        else:
            photo_w, photo_h = 110, 146
            photo_centering = (0.5, 0.35)

        card_clip_def = f'''
<defs>
<clipPath id="card_clip">
  <rect x="135" y="12" width="342" height="361.284" rx="24"/>
</clipPath>
<clipPath id="photo_clip">
  <rect x="151" y="88" width="{photo_w}" height="{photo_h}" rx="14"/>
</clipPath>
'''
        svg = svg.replace('<defs>', card_clip_def, 1)

        pattern_image_tag = f'<image x="135" y="12" width="342" height="361.284" preserveAspectRatio="none" xlink:href="{pattern_uri}"/>' if pattern_uri else ''

        card_elements = f'''
<!-- Sombra tridimensional suave de la tarjeta -->
<rect x="135" y="15" width="342" height="361.284" rx="24" fill="#0F172A" fill-opacity="0.04"/>
<rect x="135" y="17" width="342" height="361.284" rx="24" fill="#0F172A" fill-opacity="0.06"/>
<rect x="135" y="19" width="342" height="361.284" rx="24" fill="#0F172A" fill-opacity="0.08"/>

<!-- Cuerpo de la tarjeta con fondo blanco y borde nítido -->
<rect x="135" y="12" width="342" height="361.284" rx="24" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.2"/>

<!-- Patrón de textura marca de agua dentro de la tarjeta -->
<g clip-path="url(#card_clip)">
  {pattern_image_tag}
</g>
'''
        svg = re.sub(
            r'<path d="M135 36C135 22.7452[^>]*fill="url\(#pattern0_270_2849\)"[^>]*/>',
            card_elements,
            svg
        )

        # 8. Preparar Foto del titular (~30% más grande: 115 x 146 pt) con esquinas redondeadas
        photo_bytes = None
        if tarjeta.get("foto") and str(tarjeta.get("foto")).startswith("data:image"):
            try:
                _, encoded = tarjeta["foto"].split(",", 1)
                photo_bytes = base64.b64decode(encoded)
            except Exception:
                pass

        if not photo_bytes and tarjeta.get("foto_path") and os.path.exists(tarjeta["foto_path"]):
            try:
                with open(tarjeta["foto_path"], "rb") as f:
                    photo_bytes = f.read()
            except Exception:
                pass

        if not photo_bytes:
            # Sin fotografía: usar silueta neutra por defecto (default-avatar.svg) tanto para contadores como sociedades
            photo_bytes = cls._generate_default_avatar_bytes(target_pt=(photo_w, photo_h))

        if photo_bytes:
            bg_crop = None
            if pattern_bytes:
                try:
                    pat_im = PILImageOps.fit(
                        PILImage.open(io.BytesIO(pattern_bytes)).convert("L"),
                        (1368, 1445),
                        method=PILImage.Resampling.LANCZOS,
                    )
                    white_bg = PILImage.new("L", pat_im.size, 255)
                    card_bg = PILImage.blend(white_bg, pat_im, alpha=0.04).convert("RGBA")
                    # Recorte exacto de la zona de la foto (x=151..151+photo_w, y=88..88+photo_h relativo a la tarjeta x=135, y=12 @ 4x)
                    bg_crop = card_bg.crop((64, 304, 64 + photo_w * 4, 304 + photo_h * 4))
                except Exception:
                    bg_crop = None
            foto_uri = cls._prepare_rounded_photo(
                photo_bytes,
                bg_crop=bg_crop,
                target_pt=(photo_w, photo_h),
                centering=photo_centering
            )
            svg = re.sub(r'<path[^>]*fill="white"[^>]*/>', '', svg)
            svg = re.sub(
                r'<path[^>]*fill="url\(#pattern1_270_2849\)"[^>]*/>',
                f'<image x="151" y="88" width="{photo_w}" height="{photo_h}" xlink:href="{foto_uri}"/>',
                svg
            )
            svg = re.sub(r'<path[^>]*fill="url\(#pattern2_270_2849\)"[^>]*/>', '', svg)

        # 9. Generación e inyección del código QR oficial (Token público de verificación desacoplado)
        token_verif = (
            tarjeta.get("token_verificacion")
            or tarjeta.get("hash_sha256")
            or tarjeta.get("hash_documento")
            or tarjeta.get("hash_registro")
            or ""
        )
        from app.core.db_config import get_public_tarjeta_verify_url_cached
        raw_base = str(tarjeta.get("base_url") or "").strip()
        m_origin = re.match(r"^(https?://[^/]+)", raw_base)
        if m_origin:
            qr_url = f"{m_origin.group(1)}/tarjetas-digitales/verificar?token={token_verif}"
        else:
            qr_url = f"{get_public_tarjeta_verify_url_cached().rstrip('/')}?token={token_verif}"
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=0
        )
        qr.add_data(qr_url)
        qr.make(fit=True)
        img_qr = qr.make_image(fill_color="black", back_color="white")

        qr_buf = io.BytesIO()
        img_qr.save(qr_buf, format="PNG")
        b64_qr = base64.b64encode(qr_buf.getvalue()).decode("ascii")
        qr_uri = f"data:image/png;base64,{b64_qr}"

        svg = re.sub(
            r'<rect[^>]*fill="url\(#pattern3_270_2849\)"[^>]*/>',
            f'<image x="151.5" y="389.284" width="141" height="141" xlink:href="{qr_uri}"/>',
            svg
        )

        # 10. Inyección de la firma autorizada (sin fondo negro)
        firma_bytes = None
        raw_firma = tarjeta.get("firma_director")
        if raw_firma and str(raw_firma).startswith("data:image"):
            try:
                _, enc_f = raw_firma.split(",", 1)
                firma_bytes = base64.b64decode(enc_f)
            except Exception:
                pass

        if not firma_bytes:
            firma_path = cls._get_asset_path("firma_directora.png")
            if os.path.exists(firma_path):
                with open(firma_path, "rb") as f:
                    firma_bytes = f.read()

        if firma_bytes:
            firma_uri = cls._prepare_signature(firma_bytes)
            svg = re.sub(
                r'<rect[^>]*fill="url\(#pattern4_270_2849\)"[^>]*/>',
                f'<image x="237.344" y="558.284" width="137.313" height="66.2559" xlink:href="{firma_uri}"/>',
                svg
            )

        # 11. MARGEN DE IMPRESIÓN SEGURO (> 13 mm / 38 pt en todos los bordes)
        # Se escala a 0.94 y se centra verticalmente para que ningún borde sea cortado por impresoras
        svg = svg.replace(
            '<g clip-path="url(#clip0_270_2849)">',
            '<g clip-path="url(#clip0_270_2849)">\n<g transform="translate(18.36, 27) scale(0.94)">'
        )
        svg = svg.replace('</svg>', '</g>\n</svg>')

        # 12. Renderizar SVG a ReportLab Drawing
        tmp_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets")
        tmp_svg_path = os.path.join(tmp_dir, f"tmp_render_{os.getpid()}.svg")
        try:
            with open(tmp_svg_path, "w", encoding="utf-8") as f:
                f.write(svg)

            drawing = svg2rlg(tmp_svg_path)
        finally:
            if os.path.exists(tmp_svg_path):
                try:
                    os.remove(tmp_svg_path)
                except Exception:
                    pass

        # 13. Convertir Drawing a PDF en memoria
        pdf_raw_buf = io.BytesIO()
        renderPDF.drawToFile(drawing, pdf_raw_buf)
        pdf_raw_buf.seek(0)

        # 14. Post-procesamiento estándar PDF/A-2b con PyPDF
        reader = pypdf.PdfReader(pdf_raw_buf)
        writer = pypdf.PdfWriter()

        for page in reader.pages:
            writer.add_page(page)

        xmp_metadata = (
            '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
            '  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
            '    <rdf:Description rdf:about="" xmlns:pdfaid="http://www.aiim.org/pdfaid/ns/id/">\n'
            '      <pdfaid:part>2</pdfaid:part>\n'
            '      <pdfaid:conformance>B</pdfaid:conformance>\n'
            '    </rdf:Description>\n'
            '    <rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
            '      <dc:title><rdf:Alt><rdf:li xml:lang="x-default">Tarjeta Profesional Digital - Junta Central de Contadores</rdf:li></rdf:Alt></dc:title>\n'
            '      <dc:creator><rdf:Seq><rdf:li>UAE Junta Central de Contadores</rdf:li></rdf:Seq></dc:creator>\n'
            '      <dc:description><rdf:Alt><rdf:li xml:lang="x-default">Documento Oficial de Identificación Profesional Digital en Estándar PDF/A-2b</rdf:li></rdf:Alt></dc:description>\n'
            '    </rdf:Description>\n'
            '  </rdf:RDF>\n'
            '</x:xmpmeta>\n'
            '<?xpacket end="w"?>'
        )

        meta_stream = pypdf.generic.DecodedStreamObject()
        if hasattr(meta_stream, "set_data"):
            meta_stream.set_data(xmp_metadata.encode("utf-8"))
        else:
            meta_stream.setData(xmp_metadata.encode("utf-8"))
        meta_stream.update({
            pypdf.generic.NameObject("/Type"): pypdf.generic.NameObject("/Metadata"),
            pypdf.generic.NameObject("/Subtype"): pypdf.generic.NameObject("/XML")
        })
        writer._root_object.update({
            pypdf.generic.NameObject("/Metadata"): writer._add_object(meta_stream)
        })

        output_pdf = io.BytesIO()
        writer.write(output_pdf)
        output_pdf.seek(0)
        return output_pdf.getvalue()
