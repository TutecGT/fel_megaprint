from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestConsultaSat(TransactionCase):

    def consultar(self, numero, nit=None, cui=None):
        Partner = type(self.env['res.partner'])
        llamadas = []

        def datos(tipo, respuesta):
            def _datos(partner, company, valor):
                llamadas.append((tipo, valor))
                return respuesta or {'nombre': '', 'nit': '', 'mensaje': ''}
            return _datos

        with patch.object(Partner, '_datos_sat', datos('nit', nit)), patch.object(Partner, '_datos_sat_cui', datos('cui', cui)):
            resultado = self.env['res.partner'].obtener_datos_facturacion_fel(numero)
        return resultado, llamadas

    def test_dpi_valido_se_consulta_como_cui(self):
        resultado, llamadas = self.consultar('1234 56789 0101', cui={'nombre': 'PERSONA', 'nit': '1234567890101', 'mensaje': ''})
        self.assertEqual(llamadas, [('cui', '1234567890101')])
        self.assertEqual(resultado['nombre'], 'PERSONA')

    def test_nit_y_respaldo_como_cui(self):
        _resultado, llamadas = self.consultar('1234567-9', nit={'nombre': 'EMPRESA', 'nit': '12345679', 'mensaje': ''})
        self.assertEqual(llamadas, [('nit', '12345679')])
        _resultado, llamadas = self.consultar('1234567880101')  # 13 dígitos con verificador incorrecto
        self.assertEqual(llamadas, [('nit', '1234567880101'), ('cui', '1234567880101')])
