"""Exportacoes da Logistica (F4b-T26/T27): planilha XLSX e relatorios PDF. HTTP real com PostgreSQL de teste."""

from __future__ import annotations

import asyncio
import io
import re
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import fitz
from openpyxl import load_workbook
from sqlalchemy import text

from api.app.database.session import get_sessionmaker
from api.app.modules.logistics import reports
from api.app.modules.proposals.models import ProposalItem
from api.tests import test_logistics as base

LOGS_XLSX = "/api/v1/logistics/reports/logs.xlsx"


class _ExportCase(base.LogisticsApiTests):
    """Reaproveita banco, usuarios e helpers dos testes de logistica."""

    def _sql(self, statement: str, **params) -> None:
        async def run():
            async with get_sessionmaker()() as session:
                await session.execute(text(statement), params)
                await session.commit()

        asyncio.run(run())

    def _without_export(self, who: str = "viewer") -> None:
        self._sql(
            "DELETE FROM role_permissions WHERE permission_id = (SELECT id FROM permissions WHERE code = 'reports.export') "
            "AND role_id IN (SELECT role_id FROM user_roles JOIN users ON users.id = user_id WHERE username = :name)",
            name=f"log.{who}",
        )

    def _get(self, url: str, who: str = "viewer", **params):
        return self.client.get(url, params=params, headers=self._h(who))

    def _denied(self, response) -> None:
        self._err(response, 403, "PERMISSION_DENIED")


# os testes herdados ja rodam em test_logistics.py
for _name in dir(base.LogisticsApiTests):
    if _name.startswith("test_"):
        setattr(_ExportCase, _name, None)


class LogsXlsxTests(_ExportCase):
    def _sheet(self, **params):
        response = self._get(LOGS_XLSX, **params)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-disposition"], 'attachment; filename="LOGs.xlsx"')
        self.assertEqual(response.headers["content-type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        return load_workbook(io.BytesIO(response.content)).active

    def test_planilha_tem_colunas_formatos_e_filtro(self):
        log_id = self._approved_log("LOG101", ("CP 100", "CP 101"))
        self.assertEqual(self._log("LOG102", ("CP 200",)).status_code, 201)
        detail = self._get(f"/api/v1/logistics/logs/{log_id}").json()

        sheet = self._sheet(stage="aprovada")

        self.assertEqual([cell.value for cell in sheet[1]], [
            "LOG", "Estado", "Data pedida", "Data reservada", "Carregamento", "Entrega no CD", "Etapa", "Dias na etapa",
            "Propostas", "Carga", "Entregue em",
        ])
        self.assertTrue(sheet["A1"].font.b)
        days = [datetime.fromisoformat(detail[key]) for key in ("requested_date", "reserved_date", "loading_date", "delivery_date")]
        self.assertEqual([cell.value for cell in sheet[2]], [
            "LOG101", "EQT-MA", *days,
            "Aprovada para entrega", 0, 2, None, None,
        ])
        for ref in ("C2", "D2", "E2", "F2"):
            self.assertEqual(sheet[ref].number_format, "DD/MM/YYYY", ref)
        self.assertEqual(sheet.max_row, 2)
        self.assertEqual(sheet.auto_filter.ref, "A1:K2")
        self.assertEqual(sheet.column_dimensions["G"].width, 24)

    def test_texto_com_igual_nao_vira_formula(self):
        self.assertEqual(self._log("LOG101", ("CP 100",), state='=HYPERLINK("X")').status_code, 201)

        sheet = self._sheet()

        self.assertEqual((sheet["B2"].value, sheet["B2"].data_type), ('=HYPERLINK("X")', "s"))

    def test_traz_todas_as_paginas(self):
        for code, number in (("LOG101", "CP 100"), ("LOG102", "CP 101"), ("LOG103", "CP 200")):
            self.assertEqual(self._log(code, (number,)).status_code, 201)

        with patch("api.app.modules.logistics.reports.PAGE_SIZE", 2):
            sheet = self._sheet()

        self.assertEqual([row[0].value for row in sheet.iter_rows(min_row=2)], ["LOG101", "LOG102", "LOG103"])

    def test_sem_reports_export_403(self):
        self._without_export()
        self._denied(self._get(LOGS_XLSX))

    def test_sem_logistics_view_403(self):
        self._denied(self._get(LOGS_XLSX, who="none"))


def _item(proposal_id, number=None, pd="PD-1"):
    return SimpleNamespace(proposal_id=proposal_id, proposal_number=number or f"PR-{proposal_id:04d}", pd_code=pd)


def _ns_log(items, code="LOG101", delivered_on=None):
    return SimpleNamespace(code=code, loading_date=date(2026, 11, 12), delivery_date=date(2026, 11, 13), delivered_on=delivered_on, items=items)


def _ns_load(logs, departed_on=None):
    return SimpleNamespace(code="CE-05", departure_date=date(2026, 11, 20), departed_on=departed_on, logs=logs)


def _plain(html: str) -> str:
    return re.sub(r"<[^>]+>", "\n", html)


def _pages(data: bytes) -> list[str]:
    with fitz.open(stream=data, filetype="pdf") as document:
        return [" ".join(page.get_text().split()) for page in document]


ISSUED_AT = datetime(2026, 11, 13, 12, 5, tzinfo=timezone.utc)  # 09:05 em Sao Paulo


class ReportHtmlTests(unittest.TestCase):
    def test_log_tem_datas_linhas_totais_e_peso_parcial(self):
        log = _ns_log([_item(1, "A/1"), _item(2, "B/1", pd=None), _item(3, "C/1")])
        html = _plain(reports.log_report_html(log, {1: (Decimal("1234.5"), 0), 2: (None, 1), 3: (Decimal("10"), 2)}))
        for expected in (
            "LOG101", "CARREGA 12/11 ENTREGA 13/11", "A/1 – PD-1 – 1.235 Kg", "B/1 – — – —", "C/1 – PD-1 – 10 Kg *",
            "PESO TOTAL: 1.245 Kg", "* peso parcial", "2 de 3 propostas com peso ausente ou incompleto.",
        ):
            self.assertIn(expected, html)

    def test_entrega_real_e_saida_real_substituem_as_previstas(self):
        log = _ns_log([_item(1)], delivered_on=date(2026, 11, 15))
        html = _plain(reports.load_report_html(_ns_load([log], departed_on=date(2026, 11, 21)), {}))
        self.assertIn("ENTREGA 15/11", html)
        self.assertIn("SAÍDA 21/11", html)
        self.assertIn("SAÍDA 20/11", _plain(reports.load_report_html(_ns_load([log]), {})))

    def test_sem_nenhum_peso_total_e_traco_e_nao_zero(self):
        html = _plain(reports.log_report_html(_ns_log([_item(1)]), {1: (None, 2)}))
        self.assertIn("PESO TOTAL: —", html)
        self.assertNotIn("0 Kg", html)

    def test_carga_conta_proposta_repetida_uma_vez(self):
        load = _ns_load([_ns_log([_item(1), _item(2)], "LOG1"), _ns_log([_item(2), _item(3)], "LOG2")])
        html = _plain(reports.load_report_html(load, {1: (Decimal(10), 0), 2: (Decimal(20), 0), 3: (Decimal(30), 0)}))
        for expected in ("CARGA CE-05", "PESO DO LOG: 30 Kg", "PESO DO LOG: 50 Kg", "PESO TOTAL DA CARGA: 60 Kg"):
            self.assertIn(expected, html)
        self.assertNotIn("80 Kg", html)

    def test_html_escapa_texto_do_usuario(self):
        html = reports.log_report_html(_ns_log([_item(1, "<b>ACME</b>", pd="<!--u-->")], code="<img src=x>"), {})
        self.assertIn("&lt;b&gt;ACME&lt;/b&gt;", html)
        self.assertIn("&lt;!--u--&gt;", html)
        self.assertIn("&lt;img src=x&gt;", html)


class ReportPdfTests(unittest.TestCase):
    def _long(self, count=120):
        items = [_item(i) for i in range(1, count + 1)]
        weights = {i: (Decimal(10), 0) for i in range(1, count + 1)}
        return reports.render_pdf(reports.log_report_html(_ns_log(items), weights), "Maria Conceição", ISSUED_AT)

    def test_pdf_tem_rodape_com_emissor_e_pagina_x_de_y(self):
        pages = _pages(self._long())
        self.assertGreater(len(pages), 1)
        for number, page in enumerate(pages, start=1):
            self.assertIn("Emitido por Maria Conceição em 13/11/2026 09:05", page)
            self.assertIn(f"página {number} de {len(pages)}", page)

    def test_pdf_longo_tem_varias_paginas_e_todas_as_propostas(self):
        pages = _pages(self._long())
        for i in range(1, 121):
            self.assertEqual(sum(f"PR-{i:04d} –" in page for page in pages), 1, i)

    def test_titulo_do_log_nunca_fica_sozinho_no_fim_da_pagina(self):
        weights = {i: (Decimal(10), 0) for i in range(1, 80)}
        for first_size in range(12, 40):
            logs = [
                _ns_log([_item(i) for i in range(1, first_size + 1)], "LOG1"),
                _ns_log([_item(i) for i in range(60, 63)], "LOG2"),
            ]
            pages = _pages(reports.render_pdf(reports.load_report_html(_ns_load(logs), weights), "M", ISSUED_AT))
            title = next(n for n, page in enumerate(pages) if "LOG2" in page)
            self.assertIn("PR-0060 –", pages[title], first_size)
            self.assertIn("CARREGA", pages[title], first_size)

    def test_logo_embutido(self):
        with fitz.open(stream=self._long(1), filetype="pdf") as document:
            self.assertTrue(document[0].get_images())

    def test_texto_enorme_nao_trava(self):
        log = _ns_log([_item(1, "X " * 20000, pd="Y" * 20000)])
        self.assertLess(len(_pages(reports.render_pdf(reports.log_report_html(log, {}), "M", ISSUED_AT))), 5)


class ReportRoutesTests(_ExportCase):
    def tearDown(self):
        # item sem peso gera linha fiscal que impede o "downgrade base" da proxima classe de teste.
        asyncio.run(self._reset())

    def _items(self, number: str, *rows) -> None:
        async def run():
            async with get_sessionmaker()() as session:
                for index, (quantity, unit_weight, active) in enumerate(rows, start=1):
                    session.add(ProposalItem(
                        proposal_id=self.ids[number], item_number=str(index), description="item", quantity=Decimal(quantity),
                        unit_weight=None if unit_weight is None else Decimal(unit_weight), active=active,
                        produce_internally="SIM", requires_galvanization="NAO",
                    ))
                await session.commit()

        asyncio.run(run())

    def _weights(self, url: str) -> dict:
        response = self._get(url)
        self.assertEqual(response.status_code, 200, response.text)
        return {
            row["proposal_number"]: (None if row["total_kg"] is None else Decimal(row["total_kg"]), row["missing_items"])
            for row in response.json()
        }

    def test_peso_unitario_vezes_quantidade(self):
        self._items("CP 100", ("3", "10", True), ("2", "2.5", True), ("1", None, True), ("5", "0", True), ("0", "7", True), ("9", "100", False))
        self._items("CP 101", ("1", None, True))
        log_id = self._log("LOG101", ("CP 100", "CP 101")).json()["id"]

        self.assertEqual(self._weights(f"/api/v1/logistics/logs/{log_id}/report-weights"),
                         {"CP 100": (Decimal(35), 3), "CP 101": (None, 1)})

    def test_item_removido_nao_aparece_nem_soma(self):
        self._items("CP 100", ("1", "5", True))
        self._items("CP 101", ("1", "100", True))
        log_id = self._log("LOG101", ("CP 100", "CP 101")).json()["id"]
        gone = next(i for i in self._get(f"/api/v1/logistics/logs/{log_id}").json()["items"] if i["proposal_number"] == "CP 101")
        removed = self.client.post(f"/api/v1/logistics/logs/{log_id}/items/{gone['id']}/remove", json={"reason": "saiu"}, headers=self._h())
        self.assertEqual(removed.status_code, 200, removed.text)

        self.assertEqual(list(self._weights(f"/api/v1/logistics/logs/{log_id}/report-weights")), ["CP 100"])
        page = _pages(self._get(f"/api/v1/logistics/logs/{log_id}/report.pdf").content)[0]
        self.assertNotIn("CP 101", page)
        self.assertIn("PESO TOTAL: 5 Kg", page)

    def test_relatorios_do_log_e_da_carga(self):
        self._items("CP 100", ("2", "10", True))
        log_id = self._approved_log("LOG101", ("CP 100",))
        load = self._load([log_id]).json()

        self.assertEqual(self._weights(f"/api/v1/logistics/loads/{load['id']}/report-weights"), {"CP 100": (Decimal(20), 0)})
        for url, name, expected in (
            (f"/api/v1/logistics/logs/{log_id}/report.pdf", "LOG LOG101.pdf", "PESO TOTAL: 20 Kg"),
            (f"/api/v1/logistics/loads/{load['id']}/report.pdf", f"Carga {load['code']}.pdf", "PESO TOTAL DA CARGA: 20 Kg"),
        ):
            response = self._get(url)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["content-type"], "application/pdf")
            self.assertEqual(response.headers["content-disposition"], f'attachment; filename="{name}"')
            page = _pages(response.content)[0]
            self.assertIn(expected, page)
            self.assertIn("Emitido por Viewer em ", page)

    def test_nome_do_arquivo_troca_caracteres_proibidos(self):
        self.assertEqual(reports.report_filename("LOG", 'a\\b/c:d*e?f"g<h>i|j'), "LOG a_b_c_d_e_f_g_h_i_j.pdf")

    def test_log_ou_carga_inexistente_404(self):
        self.assertEqual(self._get("/api/v1/logistics/logs/999/report.pdf").status_code, 404)
        self.assertEqual(self._get("/api/v1/logistics/loads/999/report-weights").status_code, 404)

    def test_relatorio_sem_reports_export_403(self):
        self._without_export()
        self._denied(self._get("/api/v1/logistics/logs/1/report.pdf"))
        self._denied(self._get("/api/v1/logistics/loads/1/report.pdf"))
        self.assertEqual(self._get("/api/v1/logistics/logs/1/report-weights").status_code, 404)  # peso so pede logistics.view

    def test_pesos_sem_logistics_view_403(self):
        for url in ("logs/1/report-weights", "loads/1/report-weights", "logs/1/report.pdf", "loads/1/report.pdf"):
            self._denied(self._get(f"/api/v1/logistics/{url}", who="none"))


if __name__ == "__main__":
    unittest.main()
