# -*- encoding: utf-8 -*-

from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools.float_utils import float_round
import re
import requests
from lxml import etree
import logging

class Partner(models.Model):
    _inherit = 'res.partner'

    def guardar_nombre_facturacion_fel(self):
        vat = self.vat
        if self.nit_facturacion_fel:
            vat = self.nit_facturacion_fel
            
        if not vat:
            raise UserError(_("Ingrese el NIT del contacto para consultarlo en SAT."))
        res = self.obtener_datos_facturacion_fel(vat)
        if not res['nombre']:
            raise UserError(_("NIT inválido o no encontrado en SAT: %s", vat or ''))
        self.nombre_facturacion_fel = res['nombre']

    def obtener_datos_facturacion_fel(self, vat):
        # Megaprint solo acepta dígitos y K (patrón NITType): quitar guiones, espacios y puntos.
        vat = re.sub(r'[^0-9A-Za-z]', '', vat or '').upper()
        if not vat:
            return { 'nombre': '', 'nit': '', 'mensaje': '' }
        # Un DPI válido se consulta directo como CUI (un NIT no tiene 13 dígitos).
        if self.es_cui(vat):
            return self._datos_sat_cui(self.env.company, vat)
        res = self._datos_sat(self.env.company, vat)
        if not res['nombre']:
            res = self._datos_sat_cui(self.env.company, vat)
        return res
    
    def _datos_sat(self, company, vat):
        request_url = "apiv2"
        request_path = ""
        if company.pruebas_fel:
            request_url = "dev2.api"
        headers = { "Content-Type": "application/xml" }
        data = '<?xml version="1.0" encoding="UTF-8"?><SolicitaTokenRequest><usuario>{}</usuario><apikey>{}</apikey></SolicitaTokenRequest>'.format(company.usuario_fel, company.clave_fel)
        resultado_certificador_token = requests.post('https://'+request_url+'.ifacere-fel.com/'+request_path+'api/solicitarToken', data=data.encode('utf-8'), headers=headers)
        logging.info(resultado_certificador_token.text)

        datos_contribuyente = { 'nombre': '', 'nit': '', 'mensaje': '' }

        try:
            resultado_token_XML = etree.XML(bytes(resultado_certificador_token.text, encoding='utf-8'))
            if len(resultado_token_XML.xpath("//token")) > 0:
                token = resultado_token_XML.xpath("//token")[0].text

                headers = { "Content-Type": "application/xml", "authorization": "Bearer "+token }
                data = '<?xml version="1.0" encoding="UTF-8"?><RetornaDatosClienteRequest><nit>{}</nit></RetornaDatosClienteRequest>'.format(vat)
                resultado_certificador = requests.post('https://'+request_url+'.ifacere-fel.com/'+request_path+'api/retornarDatosCliente', data=data.encode('utf-8'), headers=headers)
                logging.info(resultado_certificador.text)

                resultado_certificador_XML = etree.XML(bytes(resultado_certificador.text, encoding='utf-8'))
                
                if len(resultado_certificador_XML.xpath("//listado_errores")) == 0:
                    if resultado_certificador_XML.xpath("//nombre"):
                        datos_contribuyente['nombre'] = resultado_certificador_XML.xpath("//nombre")[0].text
                        datos_contribuyente['nit'] = vat
                else:
                    datos_contribuyente['mensaje'] =  "\n".join(f"{error.findtext('cod_error')}: {error.findtext('desc_error')}" for error in resultado_certificador_XML.xpath("//listado_errores/error"))

        except Exception as e:
            logging.warning(e)
            datos_contribuyente['mensaje'] = e

        return datos_contribuyente

    def _datos_sat_cui(self, company, cui):
        request_url = "apiv2"
        if company.pruebas_fel:
            request_url = "dev2.api"
        
        headers = { "Content-Type": "application/xml" }
        data = '<?xml version="1.0" encoding="UTF-8"?><SolicitaTokenRequest><usuario>{}</usuario><apikey>{}</apikey></SolicitaTokenRequest>'.format(company.usuario_fel, company.clave_fel)
        resultado_certificador_token = requests.post('https://'+request_url+'.ifacere-fel.com/api/solicitarToken', data=data.encode('utf-8'), headers=headers)
        logging.info(resultado_certificador_token.text)

        datos_contribuyente = { 'nombre': '', 'nit': '', 'mensaje': '' }

        try:
            resultado_token_XML = etree.XML(bytes(resultado_certificador_token.text, encoding='utf-8'))
            if len(resultado_token_XML.xpath("//token")) > 0:
                token = resultado_token_XML.xpath("//token")[0].text

                headers = { "Content-Type": "application/xml", "authorization": "Bearer "+token }
                data = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><RetornaDatosClienteRequestCUI><CUI>{}</CUI></RetornaDatosClienteRequestCUI>'.format(cui)
                resultado_certificador = requests.post('https://'+request_url+'.ifacere-fel.com/api/retornarDatosClienteCui', data=data.encode('utf-8'), headers=headers)
                logging.info(resultado_certificador.text)

                resultado_certificador_XML = etree.XML(bytes(resultado_certificador.text, encoding='utf-8'))
                if len(resultado_certificador_XML.xpath("//listado_errores")) == 0:
                    if resultado_certificador_XML.xpath("//nombre"):
                        datos_contribuyente['nombre'] = resultado_certificador_XML.xpath("//nombre")[0].text
                        datos_contribuyente['nit'] = cui
                else:
                    datos_contribuyente['mensaje'] =  "\n".join(f"{error.findtext('cod_error')}: {error.findtext('desc_error')}" for error in resultado_certificador_XML.xpath("//listado_errores/error"))

        except Exception as e:
            logging.warning(e)
            datos_contribuyente['mensaje'] = e

        return datos_contribuyente
