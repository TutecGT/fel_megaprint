import uuid
from unittest.mock import Mock, patch

from lxml import etree

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged

RUTA = 'odoo.addons.fel_megaprint.models.account.requests.post'


def dte_xml(nit='40736938', total='2.04', fecha='2026-12-29T13:44:14-06:00', firma=''):
    autorizacion = '<dte:Certificacion><dte:NumeroAutorizacion Serie="S" Numero="9">%s</dte:NumeroAutorizacion></dte:Certificacion>' % firma if firma else ''
    return (
        '<dte:GTDocumento xmlns:dte="http://www.sat.gob.gt/dte/fel/0.2.0"><dte:DatosEmision>'
        '<dte:DatosGenerales Tipo="FACT" FechaHoraEmision="%s"/><dte:Emisor NITEmisor="1698826"/>'
        '<dte:Receptor IDReceptor="%s"/><dte:Totales><dte:GranTotal>%s</dte:GranTotal></dte:Totales>'
        '</dte:DatosEmision>%s</dte:GTDocumento>' % (fecha, nit, total, autorizacion))


class MegaprintSimulado:
    """Como el servicio real: recuerda los rechazados y certifica otra vez lo que se reenvía."""

    def __init__(self):
        self.intentos = {}      # identificador -> uuid
        self.certificados = {}  # uuid -> xml
        self.registros = []
        self.rechazar = False
        self.falla_consulta = False

    def __call__(self, url, data=None, headers=None, **kwargs):
        texto = data.decode() if isinstance(data, bytes) else data
        servicio = url.rsplit('/', 1)[1]
        return Mock(text=getattr(self, servicio)(etree.fromstring(texto.encode())))

    def solicitarToken(self, raiz):
        return '<r><token>T</token></r>'

    def verificarDocumento(self, raiz):
        uuid_documento = self.intentos.get(raiz.get('id'))
        if not uuid_documento:
            return '<r><tipo_respuesta>0</tipo_respuesta></r>'
        return '<r><listado_documentos><estado_documento><uuid>%s</uuid></estado_documento></listado_documentos></r>' % uuid_documento

    def retornarXML(self, raiz):
        if self.falla_consulta:
            return '<r><listado_errores><error><cod_error>500</cod_error></error></listado_errores></r>'
        xml = self.certificados.get(raiz.findtext('uuid'))
        if not xml:
            return '<r><listado_errores><error><cod_error>016</cod_error></error></listado_errores></r>'
        return '<r><xml_dte><![CDATA[%s]]></xml_dte></r>' % xml

    def solicitaFirma(self, raiz):
        return '<r><xml_dte><![CDATA[%s]]></xml_dte></r>' % raiz.findtext('xml_dte')

    def registrarDocumentoXML(self, raiz):
        identificador = raiz.get('id')
        self.registros.append(identificador)
        uuid_documento = 'UUID-%s' % len(self.registros)
        self.intentos[identificador] = uuid_documento
        if self.rechazar:
            return '<r><listado_errores><error><cod_error>FEL_RCP800</cod_error></error></listado_errores></r>'
        self.certificados[uuid_documento] = dte_xml(firma=uuid_documento)
        return '<r><xml_dte><![CDATA[%s]]></xml_dte></r>' % self.certificados[uuid_documento]

    def retornarPDF(self, raiz):
        return '<r><pdf>UERG</pdf></r>'


@tagged('post_install', '-at_install')
class TestReintento(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.write({'usuario_fel': 'U', 'clave_fel': 'C', 'pruebas_fel': False})
        cls.diario = cls.env['account.journal'].create({
            'name': 'Ventas FEL', 'type': 'sale', 'code': 'VFEL', 'error_en_historial_fel': True})
        cls.factura = cls.env['account.move'].create({
            'move_type': 'out_invoice', 'journal_id': cls.diario.id,
            'partner_id': cls.env['res.partner'].create({'name': 'Cliente'}).id})

    def setUp(self):
        super().setUp()
        self.megaprint = MegaprintSimulado()
        self.identificador = str(uuid.uuid5(uuid.NAMESPACE_OID, str(self.factura.id))).upper()

    def certificar(self):
        Move = type(self.env['account.move'])
        with patch(RUTA, self.megaprint), \
                patch.object(Move, 'requiere_certificacion', lambda move, certificador='': True), \
                patch.object(Move, 'dte_documento', lambda move: etree.fromstring(dte_xml())):
            self.factura.certificar()

    def test_primer_intento(self):
        self.certificar()
        self.assertEqual(self.megaprint.registros, [self.identificador])
        self.assertEqual(self.factura.firma_fel, 'UUID-1')
        self.assertEqual((self.factura.serie_fel, self.factura.numero_fel), ('S', '9'))

    def test_rechazada_y_corregida_se_certifica(self):
        self.megaprint.rechazar = True
        self.certificar()
        self.certificar()
        self.assertFalse(self.factura.firma_fel)
        self.megaprint.rechazar = False
        self.certificar()
        self.assertEqual(self.factura.firma_fel, 'UUID-3')
        self.assertEqual(self.megaprint.registros, [self.identificador] * 3)

    def _certificada_sin_guardar(self, **datos):
        self.megaprint.intentos[self.identificador] = 'PREVIA'
        self.megaprint.certificados['PREVIA'] = dte_xml(firma='PREVIA', **datos)

    def test_ya_certificada_recupera_firma_sin_enviar(self):
        self._certificada_sin_guardar(fecha='2026-12-29T13:40:00-06:00')
        self.certificar()
        self.assertEqual(self.factura.firma_fel, 'PREVIA')
        self.assertFalse(self.megaprint.registros)

    def test_certificada_con_otros_datos_no_se_envia_en_produccion(self):
        self._certificada_sin_guardar(total='99.00')
        self.certificar()
        self.assertFalse(self.factura.firma_fel)
        self.assertFalse(self.megaprint.registros)

    def test_en_pruebas_ignora_documento_de_otra_base(self):
        self.env.company.pruebas_fel = True
        self._certificada_sin_guardar(total='99.00')
        self.certificar()
        self.assertEqual(self.factura.firma_fel, 'UUID-1')

    def test_consulta_fallida_no_envia(self):
        self._certificada_sin_guardar()
        self.megaprint.falla_consulta = True
        self.certificar()
        self.assertFalse(self.factura.firma_fel)
        self.assertFalse(self.megaprint.registros)
        self.diario.error_en_historial_fel = False
        with self.assertRaises(ValidationError):
            self.certificar()
