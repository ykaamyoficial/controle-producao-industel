"""scripts/relatorio_propostas_duplicadas.py: agrupamento puro e guarda somente-SELECT, sem banco."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "relatorio_propostas_duplicadas", Path(__file__).resolve().parents[1] / "scripts" / "relatorio_propostas_duplicadas.py"
)
rel = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rel)


def _row(id_, number, **extra):
    return {"id": id_, "proposal_number": number, "current_status": "EM_SEPARACAO", "is_partial": False, **extra}


def test_agrupa_variantes_e_ignora_unicas_e_sem_digito():
    rows = [
        _row(1, "CP 05530"), _row(2, "CP05530"), _row(3, "cp-5531"), _row(4, "CP 05531"),
        _row(5, "CP 05532"), _row(6, "sem numero"), _row(7, ""), _row(8, None),
    ]
    groups = rel.group_duplicates(rows)
    assert [(g["key"], [p["id"] for p in g["proposals"]]) for g in groups] == [("CP5530", [1, 2]), ("CP5531", [3, 4])]


def test_parcial_nao_agrupa_com_a_mae_mas_agrupa_com_outra_variante_do_mesmo_parcial():
    rows = [_row(1, "CP 05530"), _row(2, "CP 05530-1", is_partial=True), _row(3, "CP05530-1", is_partial=True)]
    groups = rel.group_duplicates(rows)
    assert [(g["key"], [p["id"] for p in g["proposals"]]) for g in groups] == [("CP5530-1", [2, 3])]


def test_sem_duplicatas_total_zero():
    text = rel.format_text(rel.group_duplicates([_row(1, "CP 1"), _row(2, "CP 2")]))
    assert text == "Total de grupos duplicados: 0"


def test_texto_traz_contagens_e_nao_traz_cliente():
    rows = [
        _row(1, "CP 05530", items=3, events=4, remanagements=1, stock_deducted=True, customer_name="CLIENTE SECRETO"),
        _row(2, "CP05530", items=0, events=0, remanagements=0, stock_deducted=False),
    ]
    # o relatorio nunca seleciona cliente; mesmo que a linha traga, o texto nao o imprime
    text = rel.format_text(rel.group_duplicates(rows))
    assert "CLIENTE SECRETO" not in text
    assert "itens=3 movimentos=6" in text and "itens=0 movimentos=0" in text
    assert text.splitlines()[-1] == "Total de grupos duplicados: 1"
    assert "customer" not in rel.PROPOSALS_SQL.lower()


def test_json_valido_com_total():
    data = json.loads(rel.format_json(rel.group_duplicates([_row(1, "CP 7"), _row(2, "CP07")])))
    assert data["total_grupos"] == 1 and data["grupos"][0]["key"] == "CP7"


def test_sql_do_relatorio_e_somente_select():
    assert rel.assert_select_only(rel.PROPOSALS_SQL) == rel.PROPOSALS_SQL


@pytest.mark.parametrize("sql", [
    "UPDATE proposals SET active = false",
    "DELETE FROM proposals",
    "SELECT 1; DROP TABLE proposals",
    "INSERT INTO proposals VALUES (1)",
    "WITH x AS (DELETE FROM proposals RETURNING id) SELECT * FROM x",
    "ALTER TABLE proposals ADD COLUMN x int",
])
def test_recusa_qualquer_escrita(sql):
    with pytest.raises(ValueError):
        rel.assert_select_only(sql)
