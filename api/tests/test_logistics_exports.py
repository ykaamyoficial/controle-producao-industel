"""Exportacoes da Logistica (F4b-T26/T27): planilha XLSX e relatorios PDF. HTTP real com PostgreSQL de teste."""

from __future__ import annotations

import asyncio
import io
import unittest
from datetime import datetime
from unittest.mock import patch

from openpyxl import load_workbook
from sqlalchemy import text

from api.app.database.session import get_sessionmaker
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


if __name__ == "__main__":
    unittest.main()
