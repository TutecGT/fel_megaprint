# -*- encoding: utf-8 -*-

from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools.float_utils import float_round

from datetime import datetime
import base64
from lxml import etree
import requests

import html
import uuid

import logging

class AccountMove(models.Model):
    _inherit = "account.move"

    pdf_fel = fields.Binary('PDF FEL', copy=False)
    name_pdf_fel = fields.Char('Nombre archivo PDF FEL', default='fel.pdf', size=32)
    
    def _post(self, soft=True):
        if self.env.context.get('skip_fel_certification'):
            return super(AccountMove, self)._post(soft)
        # Igual que Infile (aquíH e3d7ae2): un error de certificación se levanta en certificar()
        # y la factura no se publica; si no hay error, siempre se publica.
        self.certificar()
        return super(AccountMove, self)._post(soft)

    # "No se ha encontrado un documento con el uuid enviado"
    MEGAPRINT_NO_ENCONTRADO = '016'

    @api.model
    def _megaprint_datos_dte(self, raiz):
        """Datos que identifican un DTE, para comparar el certificado con el de la factura."""
        ns = {'dte': 'http://www.sat.gob.gt/dte/fel/0.2.0'}
        atributo = lambda ruta: (raiz.xpath(ruta, namespaces=ns) or [''])[0]
        return (
            atributo('.//dte:DatosGenerales/@Tipo'),
            atributo('.//dte:Emisor/@NITEmisor'),
            atributo('.//dte:Receptor/@IDReceptor'),
            atributo('.//dte:DatosGenerales/@FechaHoraEmision')[:10],
            float(atributo('.//dte:GranTotal/text()') or 0),
        )

    def _megaprint_buscar_certificado(self, dte, uuid_factura, url_api, headers):
        """Busca si Megaprint ya certificó esta factura. Devuelve (xml_certificado, error).

        A diferencia de Infile, reenviar una factura ya certificada NO devuelve la existente: Megaprint
        emite otra. Por eso solo se envía (ambos valores en False) cuando es seguro que no hay ninguna.
        Un documento rechazado también aparece en verificarDocumento, pero no tiene XML.
        """
        self.ensure_one()
        data = '<?xml version="1.0" encoding="UTF-8"?><VerificaDocumentoRequest id="{}"></VerificaDocumentoRequest>'.format(uuid_factura)
        r = requests.post(url_api+'verificarDocumento', data=data.encode('utf-8'), headers=headers)
        logging.warning(data)
        logging.warning(r.text)
        resultadoXML = etree.XML(bytes(r.text, encoding='utf-8'))
        uuids = [nodo.text for nodo in resultadoXML.xpath("//listado_documentos//uuid") if nodo.text]
        if resultadoXML.xpath("//listado_errores") or (resultadoXML.xpath("//listado_documentos") and not uuids):
            return False, r.text

        for uuid_documento in uuids:
            data = '<?xml version="1.0" encoding="UTF-8"?><RetornaXMLRequest><uuid>{}</uuid></RetornaXMLRequest>'.format(uuid_documento)
            r = requests.post(url_api+'retornarXML', data=data.encode('utf-8'), headers=headers)
            resultadoXML = etree.XML(bytes(r.text, encoding='utf-8'))
            if resultadoXML.xpath("//xml_dte"):
                xml_certificado = resultadoXML.xpath("//xml_dte")[0].text
                certificado = etree.XML(bytes(xml_certificado, encoding='utf-8'))
                if self._megaprint_datos_dte(certificado) == self._megaprint_datos_dte(dte):
                    return xml_certificado, False
                # En pruebas, el número interno se repite al reconstruir la base: es de otra factura.
                if not self.company_id.pruebas_fel:
                    return False, _(
                        "Megaprint ya certificó esta factura con otros datos (autorización %s). "
                        "Revise ese documento antes de volver a certificar.", uuid_documento)
            elif [nodo.text for nodo in resultadoXML.xpath("//cod_error")] != [self.MEGAPRINT_NO_ENCONTRADO]:
                return False, r.text
        return False, False

    def certificar(self):
        for factura in self:
            if factura.requiere_certificacion('megaprint'):
                self.ensure_one()
                
                if factura.error_pre_validacion():
                    return
                
                dte = factura.dte_documento()
                logging.warning(dte)
                xml_sin_firma = etree.tostring(dte, encoding="UTF-8").decode("utf-8")
                xmls_base64 = base64.b64encode(xml_sin_firma.encode("utf-8"))
                logging.warning(xml_sin_firma)

                request_url = "apiv2"
                request_path = ""
                request_url_firma = ""
                if factura.company_id.pruebas_fel:
                    request_url = "dev2.api"
                    request_path = ""
                    request_url_firma = "dev."

                headers = { "Content-Type": "application/xml" }
                data = '<?xml version="1.0" encoding="UTF-8"?><SolicitaTokenRequest><usuario>{}</usuario><apikey>{}</apikey></SolicitaTokenRequest>'.format(factura.company_id.usuario_fel, factura.company_id.clave_fel)
                r = requests.post('https://'+request_url+'.ifacere-fel.com/'+request_path+'api/solicitarToken', data=data.encode('utf-8'), headers=headers)
                resultadoXML = etree.XML(bytes(r.text, encoding='utf-8'))

                if len(resultadoXML.xpath("//token")) > 0:
                    token = resultadoXML.xpath("//token")[0].text
                    url_api = 'https://'+request_url+'.ifacere-fel.com/'+request_path+'api/'
                    headers = { "Content-Type": "application/xml", "authorization": "Bearer "+token }

                    uuid_factura = str(uuid.uuid5(uuid.NAMESPACE_OID, str(factura.id))).upper()
                    xml_certificado, error = factura._megaprint_buscar_certificado(dte, uuid_factura, url_api, headers)
                    if error:
                        factura.error_certificador(error)
                        continue

                    if not xml_certificado:
                        data = '<?xml version="1.0" encoding="UTF-8"?><FirmaDocumentoRequest id="{}"><xml_dte><![CDATA[{}]]></xml_dte></FirmaDocumentoRequest>'.format(uuid_factura, xml_sin_firma)
                        r = requests.post('https://'+request_url_firma+'api.soluciones-mega.com/api/solicitaFirma', data=data.encode('utf-8'), headers=headers)
                        logging.warning(r.text)
                        resultadoXML = etree.XML(bytes(r.text, encoding='utf-8'))
                        if not resultadoXML.xpath("//xml_dte"):
                            factura.error_certificador(r.text)
                            continue
                        xml_con_firma = resultadoXML.xpath("//xml_dte")[0].text

                        data = '<?xml version="1.0" encoding="UTF-8"?><RegistraDocumentoXMLRequest id="{}"><xml_dte><![CDATA[{}]]></xml_dte></RegistraDocumentoXMLRequest>'.format(uuid_factura, xml_con_firma)
                        logging.warning(data)
                        r = requests.post(url_api+'registrarDocumentoXML', data=data.encode('utf-8'), headers=headers)
                        logging.warning(r.text)
                        resultadoXML = etree.XML(bytes(r.text, encoding='utf-8'))
                        if resultadoXML.xpath("//listado_errores"):
                            factura.error_certificador(r.text)
                            continue
                        xml_certificado = resultadoXML.xpath("//xml_dte")[0].text

                    xml_certificado_root = etree.XML(bytes(xml_certificado, encoding='utf-8'))
                    numero_autorizacion = xml_certificado_root.find(".//{http://www.sat.gob.gt/dte/fel/0.2.0}NumeroAutorizacion")

                    factura.firma_fel = numero_autorizacion.text
                    factura.serie_fel = numero_autorizacion.get("Serie")
                    factura.numero_fel = numero_autorizacion.get("Numero")
                    factura.documento_xml_fel = xmls_base64
                    factura.resultado_xml_fel = base64.b64encode(bytes(xml_certificado, encoding='utf-8'))
                    factura.certificador_fel = "megaprint"

                    data = '<?xml version="1.0" encoding="UTF-8"?><RetornaPDFRequest><uuid>{}</uuid></RetornaPDFRequest>'.format(factura.firma_fel)
                    r = requests.post(url_api+'retornarPDF', data=data, headers=headers)
                    resultadoXML = etree.XML(bytes(r.text, encoding='utf-8'))
                    if len(resultadoXML.xpath("//listado_errores")) == 0:
                        factura.pdf_fel = resultadoXML.xpath("//pdf")[0].text
                    else:
                        factura.error_certificador(r.text)

                else:
                    factura.error_certificador(r.text)

        return True

    def _anular_fel_certificador(self):
        self.ensure_one()
        factura = self

        if not factura.requiere_certificacion('megaprint'):
            return super(AccountMove, self)._anular_fel_certificador()

        dte = factura.dte_anulacion()
        logging.warning(dte)
        xml_sin_firma = etree.tostring(dte, encoding="UTF-8").decode("utf-8")
        xmls_base64 = base64.b64encode(xml_sin_firma.encode("utf-8"))

        request_url = "apiv2"
        request_path = ""
        request_url_firma = ""
        if factura.company_id.pruebas_fel:
            request_url = "dev2.api"
            request_path = ""
            request_url_firma = "dev."

        headers = { "Content-Type": "application/xml" }
        data = '<?xml version="1.0" encoding="UTF-8"?><SolicitaTokenRequest><usuario>{}</usuario><apikey>{}</apikey></SolicitaTokenRequest>'.format(factura.company_id.usuario_fel, factura.company_id.clave_fel)
        r = requests.post('https://'+request_url+'.ifacere-fel.com/'+request_path+'api/solicitarToken', data=data, headers=headers)
        resultadoXML = etree.XML(bytes(r.text, encoding='utf-8'))

        if len(resultadoXML.xpath("//token")) > 0:
            token = resultadoXML.xpath("//token")[0].text
            uuid_factura = str(uuid.uuid5(uuid.NAMESPACE_OID, str(factura.id))).upper()

            headers = { "Content-Type": "application/xml", "authorization": "Bearer "+token }
            data = '<?xml version="1.0" encoding="UTF-8"?><FirmaDocumentoRequest id="{}"><xml_dte><![CDATA[{}]]></xml_dte></FirmaDocumentoRequest>'.format(uuid_factura, xml_sin_firma)
            r = requests.post('https://'+request_url_firma+'api.soluciones-mega.com/api/solicitaFirma', data=data.encode('utf-8'), headers=headers)
            logging.warning(r.text)
            resultadoXML = etree.XML(bytes(r.text, encoding='utf-8'))
            if len(resultadoXML.xpath("//xml_dte")) > 0:
                xml_con_firma = html.unescape(resultadoXML.xpath("//xml_dte")[0].text)

                headers = { "Content-Type": "application/xml", "authorization": "Bearer "+token }
                data = '<?xml version="1.0" encoding="UTF-8"?><AnulaDocumentoXMLRequest id="{}"><xml_dte><![CDATA[{}]]></xml_dte></AnulaDocumentoXMLRequest>'.format(uuid_factura, xml_con_firma)
                logging.warning(data)
                r = requests.post('https://'+request_url+'.ifacere-fel.com/'+request_path+'api/anularDocumentoXML', data=data.encode('utf-8'), headers=headers)
                resultadoXML = etree.XML(bytes(r.text, encoding='utf-8'))

                if len(resultadoXML.xpath("//listado_errores")) > 0:
                    raise UserError(r.text)

                vals = {
                    'documento_xml_fel': xmls_base64,
                    'documento_xml_fel_name': 'documento_anulacion_fel.xml',
                    'resultado_xml_fel': base64.b64encode(bytes(r.text, encoding='utf-8')),
                    'resultado_xml_fel_name': 'resultado_anulacion_fel.xml',
                }
                if 'pdf_fel' in factura._fields:
                    vals.update({
                        'pdf_fel': False,
                        'name_pdf_fel': 'anulacion_fel.pdf',
                    })
                return vals
            else:
                raise UserError(r.text)
        else:
            raise UserError(r.text)

    def button_cancel(self):
        return super(AccountMove, self).button_cancel()

class ResCompany(models.Model):
    _inherit = "res.company"

    usuario_fel = fields.Char('Usuario FEL')
    clave_fel = fields.Char('Clave FEL')
    pruebas_fel = fields.Boolean('Modo de Pruebas FEL')
    certificador_fel = fields.Selection(selection_add=[('megaprint', 'Megaprint')])    
