import json
from datetime import date
from decimal import Decimal

from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import Empleado, LicenciaMedica, RegistroAuditoria

TEST_API_TOKEN = 'a' * 64


@override_settings(API_ACCESS_TOKEN=TEST_API_TOKEN, API_RATE_LIMIT_PER_MIN=30)
class ApiRestSeguraTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.auth_headers = {'HTTP_AUTHORIZATION': f'Bearer {TEST_API_TOKEN}'}
        self.empleado = Empleado.objects.create(
            rut='11.111.111-1',
            primer_nombre='María',
            apellido_paterno='González',
            apellido_materno='Rojas',
            fecha_nacimiento=date(1992, 5, 14),
            direccion='Av. O Higgins 1234',
            telefono='+56912345678',
            email='maria.gonzalez@seguridadltda.cl',
            cargo='Guardia de Seguridad',
            centro_costo='CC-300',
            tipo_contrato='INDEFINIDO',
            fecha_ingreso=date(2024, 3, 1),
            prevision='FONASA',
            afp='HABITAT',
        )

    def test_rechaza_sin_token_bearer(self):
        res = self.client.get(reverse('api_fichas_list'))
        self.assertEqual(res.status_code, 401)

    def test_rechaza_token_en_query_string(self):
        res = self.client.get(f"{reverse('api_fichas_list')}?token={TEST_API_TOKEN}")
        self.assertEqual(res.status_code, 400)

    def test_api_status_retorna_version_y_controles(self):
        res = self.client.get(reverse('api_status'), **self.auth_headers)
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body['version'], '1.1.0')
        self.assertEqual(body['estado'], 'operativo')
        self.assertTrue(body['controles_activos']['enmascaramiento_pii'])

    def test_lista_fichas_enmascara_pii(self):
        res = self.client.get(reverse('api_fichas_list'), **self.auth_headers)
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body['total'], 1)
        ficha = body['results'][0]
        self.assertEqual(ficha['rut_enmascarado'], '11.**.-1')
        self.assertNotIn('direccion', ficha)
        self.assertNotIn('telefono', ficha)

    def test_crear_y_listar_licencia_via_api(self):
        payload = {
            'codigo_reloj_control': self.empleado.codigo_reloj_control,
            'fecha_inicio': '2026-12-02',
            'fecha_fin': '2026-12-05',
            'tipo_licencia': 'ENFERMEDAD',
            'dias': 4,
            'monto': '120000.00',
            'motivo': 'Reposo médico certificado por consulta ambulatoria',
        }
        res_post = self.client.post(
            reverse('api_licencias'),
            data=json.dumps(payload),
            content_type='application/json',
            **self.auth_headers,
        )
        self.assertEqual(res_post.status_code, 201)
        self.assertTrue(LicenciaMedica.objects.filter(empleado=self.empleado).exists())
        self.assertTrue(RegistroAuditoria.objects.filter(entidad='API REST - Licencia Médica').exists())

        res_get = self.client.get(reverse('api_licencias'), **self.auth_headers)
        self.assertEqual(res_get.status_code, 200)
        item = res_get.json()['results'][0]
        self.assertNotIn('motivo', item)
        self.assertNotIn('monto', item)

    def test_rechaza_campos_no_autorizados_mass_assignment(self):
        payload = {
            'codigo_reloj_control': self.empleado.codigo_reloj_control,
            'fecha_inicio': '2026-12-02',
            'fecha_fin': '2026-12-05',
            'tipo_licencia': 'ENFERMEDAD',
            'dias': 4,
            'monto': '120000.00',
            'motivo': 'Reposo médico válido',
            'registrado_por_id': 1,
        }
        res = self.client.post(
            reverse('api_licencias'),
            data=json.dumps(payload),
            content_type='application/json',
            **self.auth_headers,
        )
        self.assertEqual(res.status_code, 400)