import hmac
import ipaddress
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db.models import Count
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import Empleado, LicenciaMedica, RegistroAuditoria
from .security_utils import (
    enmascarar_rut_log,
    sanitizar_directivas_ssi,
    sanitizar_texto_log,
)

JSON_CONTENT_TYPE = 'application/json'
MAX_API_BODY_BYTES = 16 * 1024  # 16 KB
MAX_PAGE_SIZE = 50
DEFAULT_PAGE_SIZE = 20
MIN_TOKEN_LENGTH = 32

ALLOWED_LICENCIA_FIELDS = {
    'codigo_reloj_control',
    'fecha_inicio',
    'fecha_fin',
    'tipo_licencia',
    'dias',
    'monto',
    'motivo',
}


def _json_response(payload: dict, status: int = 200, extra_headers: dict | None = None) -> JsonResponse:
    """Construye una respuesta JSON con cabeceras de seguridad anti-caché."""
    response = JsonResponse(payload, status=status)
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, private'
    response['Pragma'] = 'no-cache'
    response['X-Content-Type-Options'] = 'nosniff'
    if extra_headers:
        for key, value in extra_headers.items():
            response[key] = value
    return response


def _extraer_ip_cliente(request) -> str | None:
    """
    Extrae la primera IP válida del cliente detrás de proxies (Cloudflare/Render)
    para evitar errores de sintaxis en el tipo nativo inet de PostgreSQL.
    """
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    candidata = forwarded.split(',')[0].strip() if forwarded else request.META.get('REMOTE_ADDR', '').strip()
    if not candidata:
        return None
    try:
        return str(ipaddress.ip_address(candidata))
    except ValueError:
        return None


def _registrar_auditoria_api(request, accion: str, entidad: str, detalle: str) -> None:
    """Registra eventos de la API REST sanitizando contra CWE-117."""
    RegistroAuditoria.objects.create(
        usuario=None,
        accion=sanitizar_texto_log(accion, 15),
        entidad=sanitizar_texto_log(entidad, 50),
        detalle=sanitizar_texto_log(detalle, 255),
        ip_origen=_extraer_ip_cliente(request),
    )


def _verificar_rate_limit(request) -> bool:
    """Aplica ventana fija de 60 segundos por IP (OWASP API4)."""
    ip = _extraer_ip_cliente(request) or 'unknown'
    limite = getattr(settings, 'API_RATE_LIMIT_PER_MIN', 60)
    ventana = int(timezone.now().timestamp() // 60)
    cache_key = f"api_rl:{ip}:{ventana}"
    conteo = cache.get(cache_key, 0) + 1
    cache.set(cache_key, conteo, timeout=65)
    return conteo <= limite


def api_security_required(allowed_methods: tuple[str, ...]):
    """
    Decorador de seguridad para endpoints REST stateless:
    - Controla métodos HTTP permitidos (API5 / API8)
    - Aplica Rate Limiting (API4)
    - Rechaza tokens en query string y valida Bearer Token en tiempo constante (API2)
    """
    def decorator(view_func):
        @csrf_exempt
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if request.method not in allowed_methods:
                return _json_response(
                    {'error': 'Método HTTP no permitido.'},
                    status=405,
                    extra_headers={'Allow': ', '.join(allowed_methods)},
                )

            if not _verificar_rate_limit(request):
                return _json_response(
                    {'error': 'Límite de solicitudes excedido. Intente nuevamente en 60 segundos.'},
                    status=429,
                    extra_headers={'Retry-After': '60'},
                )

            if any(param in request.GET for param in ('token', 'api_key', 'access_token')):
                return _json_response(
                    {'error': 'Por seguridad, el token no debe enviarse en la URL. Use cabecera Authorization: Bearer.'},
                    status=400,
                )

            expected_token = getattr(settings, 'API_ACCESS_TOKEN', '')
            if not expected_token or len(expected_token) < MIN_TOKEN_LENGTH:
                return _json_response(
                    {'error': 'Servicio API no configurado correctamente en el servidor.'},
                    status=503,
                )

            auth_header = request.META.get('HTTP_AUTHORIZATION', '')
            if not auth_header.startswith('Bearer '):
                return _json_response(
                    {'error': 'Autenticación requerida. Incluya cabecera Authorization: Bearer <token>.'},
                    status=401,
                    extra_headers={'WWW-Authenticate': 'Bearer'},
                )

            provided_token = auth_header[7:].strip()
            if not provided_token or not hmac.compare_digest(provided_token, expected_token):
                return _json_response(
                    {'error': 'Token de acceso inválido o revocado.'},
                    status=401,
                    extra_headers={'WWW-Authenticate': 'Bearer'},
                )

            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator


def _serializar_empleado_seguro(empleado: Empleado) -> dict:
    """Serializa datos laborales minimizando PII (OWASP API3 - BOPLA)."""
    return {
        'codigo_reloj_control': empleado.codigo_reloj_control,
        'rut_enmascarado': enmascarar_rut_log(empleado.rut),
        'nombre_completo': empleado.nombre_completo,
        'cargo': empleado.cargo,
        'centro_costo': empleado.centro_costo,
        'centro_costo_display': empleado.get_centro_costo_display(),
        'tipo_contrato': empleado.tipo_contrato,
        'tipo_contrato_display': empleado.get_tipo_contrato_display(),
        'fecha_ingreso': empleado.fecha_ingreso.isoformat(),
        'prevision': empleado.prevision,
        'afp': empleado.afp,
        'cargas_familiares_count': getattr(empleado, 'num_cargas', 0),
    }


def _serializar_licencia_segura(licencia: LicenciaMedica) -> dict:
    """Serializa licencia médica ocultando diagnóstico clínico sensible (Ley 20.584)."""
    return {
        'id': licencia.id,
        'empleado_codigo': licencia.empleado.codigo_reloj_control,
        'empleado_nombre': licencia.empleado.nombre_completo,
        'rut_enmascarado': enmascarar_rut_log(licencia.empleado.rut),
        'tipo_licencia': licencia.tipo_licencia,
        'tipo_licencia_display': licencia.get_tipo_licencia_display(),
        'fecha_inicio': licencia.fecha_inicio.isoformat(),
        'fecha_fin': licencia.fecha_fin.isoformat(),
        'dias': licencia.dias,
        'creado_en': licencia.creado_en.isoformat(),
    }


@api_security_required(('GET',))
def api_status(request):
    """Endpoint de verificación de estado, versión y controles activos de la API REST."""
    return _json_response({
        'servicio': 'ERP Seguridad LTDA - API REST Módulo RRHH',
        'version': '1.1.0',
        'estado': 'operativo',
        'controles_activos': {
            'esquema_autorizacion': 'Bearer HTTP Header',
            'rate_limit_por_minuto': getattr(settings, 'API_RATE_LIMIT_PER_MIN', 60),
            'enmascaramiento_pii': True,
            'auditoria_cwe117': True,
        },
        'timestamp': timezone.now().isoformat(),
    })


@api_security_required(('GET',))
def api_fichas_list(request):
    """Lista paginada de fichas laborales con minimización de PII."""
    try:
        page = max(1, int(request.GET.get('page', 1)))
        page_size = min(MAX_PAGE_SIZE, max(1, int(request.GET.get('page_size', DEFAULT_PAGE_SIZE))))
    except ValueError:
        return _json_response({'error': 'Parámetros de paginación inválidos.'}, status=400)

    queryset = Empleado.objects.annotate(num_cargas=Count('cargas_familiares')).order_by('codigo_reloj_control')

    centro_costo = request.GET.get('centro_costo', '').strip().upper()
    if centro_costo:
        codigos_validos = {code for code, _ in Empleado.CENTRO_COSTO_CHOICES}
        if centro_costo not in codigos_validos:
            return _json_response({'error': 'Filtro centro_costo no válido.'}, status=400)
        queryset = queryset.filter(centro_costo=centro_costo)

    paginator = Paginator(queryset, page_size)
    page_obj = paginator.get_page(page)

    return _json_response({
        'total': paginator.count,
        'page': page_obj.number,
        'total_pages': paginator.num_pages,
        'results': [_serializar_empleado_seguro(emp) for emp in page_obj.object_list],
    })


@api_security_required(('GET',))
def api_ficha_detail(request, codigo: str):
    """Obtiene una ficha laboral por su código de reloj control (mitiga enumeración IDOR/BOLA)."""
    codigo_limpio = sanitizar_texto_log(codigo, 20).upper()
    empleado = (
        Empleado.objects.annotate(num_cargas=Count('cargas_familiares'))
        .filter(codigo_reloj_control=codigo_limpio)
        .first()
    )
    if empleado is None:
        return _json_response({'error': 'Ficha de empleado no encontrada.'}, status=404)

    return _json_response({'data': _serializar_empleado_seguro(empleado)})


def _parsear_payload_licencia(data: dict) -> tuple[dict | None, str | None]:
    """Valida estrictamente el esquema y tipos del payload JSON de licencia médica."""
    if not isinstance(data, dict):
        return None, 'El cuerpo JSON debe ser un objeto válido.'

    campos_extra = set(data.keys()) - ALLOWED_LICENCIA_FIELDS
    if campos_extra:
        return None, f"Campos no permitidos en la solicitud: {', '.join(sorted(campos_extra))}."

    faltantes = ALLOWED_LICENCIA_FIELDS - set(data.keys())
    if faltantes:
        return None, f"Faltan campos obligatorios: {', '.join(sorted(faltantes))}."

    codigo = sanitizar_texto_log(data.get('codigo_reloj_control'), 20).upper()
    empleado = Empleado.objects.filter(codigo_reloj_control=codigo).first()
    if empleado is None:
        return None, 'Empleado no encontrado para el codigo_reloj_control indicado.'

    tipos_validos = {code for code, _ in LicenciaMedica.TIPO_LICENCIA_CHOICES}
    tipo_licencia = str(data.get('tipo_licencia', '')).strip().upper()
    if tipo_licencia not in tipos_validos:
        return None, 'El campo tipo_licencia no es válido.'

    try:
        fecha_inicio = date.fromisoformat(str(data.get('fecha_inicio', '')).strip())
        fecha_fin = date.fromisoformat(str(data.get('fecha_fin', '')).strip())
    except ValueError:
        return None, 'Las fechas deben tener formato ISO YYYY-MM-DD.'

    if fecha_fin < fecha_inicio:
        return None, 'La fecha_fin no puede ser anterior a fecha_inicio.'

    dias_raw = data.get('dias')
    if isinstance(dias_raw, bool) or not isinstance(dias_raw, int) or dias_raw < 1 or dias_raw > 365:
        return None, 'El campo dias debe ser un entero entre 1 y 365.'

    try:
        monto = Decimal(str(data.get('monto')))
    except (InvalidOperation, TypeError):
        return None, 'El campo monto debe ser numérico válido.'
    if monto < Decimal('0.00') or monto > Decimal('99999999.99'):
        return None, 'El campo monto está fuera de rango permitido.'

    motivo_limpio = sanitizar_directivas_ssi(str(data.get('motivo', '')).strip())
    if len(motivo_limpio) < 5 or len(motivo_limpio) > 1000:
        return None, 'El campo motivo debe tener entre 5 y 1000 caracteres.'

    return {
        'empleado': empleado,
        'fecha_inicio': fecha_inicio,
        'fecha_fin': fecha_fin,
        'tipo_licencia': tipo_licencia,
        'dias': dias_raw,
        'monto': monto,
        'motivo': motivo_limpio,
    }, None


@api_security_required(('GET', 'POST'))
def api_licencias(request):
    """
    GET: Lista licencias médicas sin exponer diagnóstico clínico (BOPLA / Ley 20.584).
    POST: Registra una nueva licencia médica validando esquema JSON y auditando el evento.
    """
    if request.method == 'GET':
        try:
            page = max(1, int(request.GET.get('page', 1)))
            page_size = min(MAX_PAGE_SIZE, max(1, int(request.GET.get('page_size', DEFAULT_PAGE_SIZE))))
        except ValueError:
            return _json_response({'error': 'Parámetros de paginación inválidos.'}, status=400)

        queryset = LicenciaMedica.objects.select_related('empleado').order_by('-fecha_inicio', '-id')
        paginator = Paginator(queryset, page_size)
        page_obj = paginator.get_page(page)

        return _json_response({
            'total': paginator.count,
            'page': page_obj.number,
            'total_pages': paginator.num_pages,
            'results': [_serializar_licencia_segura(lic) for lic in page_obj.object_list],
        })

    # POST
    content_type = request.META.get('CONTENT_TYPE', '')
    if JSON_CONTENT_TYPE not in content_type.lower():
        return _json_response({'error': 'Content-Type debe ser application/json.'}, status=415)

    if len(request.body) > MAX_API_BODY_BYTES:
        return _json_response({'error': 'Payload excede el tamaño máximo de 16 KB.'}, status=413)

    try:
        payload_raw = json.loads(request.body.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _json_response({'error': 'JSON malformado o codificación inválida.'}, status=400)

    datos_validados, error_msg = _parsear_payload_licencia(payload_raw)
    if error_msg:
        return _json_response({'error': error_msg}, status=400)

    licencia = LicenciaMedica.objects.create(**datos_validados)
    _registrar_auditoria_api(
        request,
        accion='CREAR',
        entidad='API REST - Licencia Médica',
        detalle=(
            f"Licencia {licencia.tipo_licencia} ({licencia.dias}d) registrada vía API "
            f"para {licencia.empleado.codigo_reloj_control} ({enmascarar_rut_log(licencia.empleado.rut)})."
        ),
    )

    return _json_response(
        {
            'message': 'Licencia médica registrada correctamente.',
            'data': _serializar_licencia_segura(licencia),
        },
        status=201,
    )