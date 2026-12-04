"""Exportacao de usuarios para o Almox+ (usuarios ficticios, sem banco)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from argon2 import PasswordHasher

from api.app.modules.auth.models import User
from api.app.modules.auth.security import verify_password
from scripts import exportar_usuarios_almox as exportar

AGORA = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
HASH_FALSO = "$argon2id$v=19$m=65536,t=3,p=2$ficticio$ficticio"


def usuario(numero: int, **campos) -> User:
    base = {
        "id": numero,
        "username": f"pessoa{numero}",
        "display_name": f"Pessoa Ficticia {numero}",
        "email": None,
        "active": True,
        "is_superuser": False,
        "password_hash": HASH_FALSO,
    }
    return User(**(base | campos))


def test_exportacao_tem_so_os_campos_do_contrato():
    saida = exportar.montar_exportacao(
        [usuario(2, active=False, is_superuser=True), usuario(1, email="um@example.com")], AGORA
    )
    assert set(saida) == {"gerado_em", "usuarios"}
    assert saida["gerado_em"] == AGORA.isoformat()
    assert [u["id"] for u in saida["usuarios"]] == [1, 2]
    assert saida["usuarios"][1] == {
        "id": 2,
        "username": "pessoa2",
        "display_name": "Pessoa Ficticia 2",
        "email": None,
        "active": False,
        "is_superuser": True,
        "password_hash": HASH_FALSO,
    }


def test_destino_dentro_do_repositorio_ou_existente_e_recusado(tmp_path):
    existente = tmp_path / "ja.json"
    existente.write_text("{}", encoding="utf-8")
    repositorio = tmp_path / "repo"
    (repositorio / ".git").mkdir(parents=True)
    (repositorio / "sub").mkdir()
    for destino in (existente, repositorio / "saida.json", repositorio / "sub" / "saida.json"):
        with pytest.raises(ValueError):
            exportar.validar_destino(destino)
    livre = tmp_path / "saida.json"
    assert exportar.validar_destino(livre) == livre.resolve()


class SessaoFalsa:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def scalars(self, _consulta):
        return [usuario(1, email="um@example.com")]


def test_saida_do_programa_nao_mostra_hash(tmp_path, capsys, monkeypatch):
    async def nada():
        return None

    monkeypatch.setattr(exportar, "get_sessionmaker", lambda: SessaoFalsa)
    monkeypatch.setattr(exportar, "dispose_engine", nada)
    destino = tmp_path / "usuarios.json"
    assert exportar.main([str(destino)]) == 0
    tela = capsys.readouterr()
    assert "1" in tela.out and str(destino.resolve()) in tela.out
    for proibido in ("argon2", "um@example.com"):
        assert proibido not in tela.out + tela.err
    assert json.loads(destino.read_text(encoding="utf-8"))["usuarios"][0]["password_hash"] == HASH_FALSO

    antes = destino.read_bytes()
    assert exportar.main([str(destino)]) != 0  # nunca sobrescreve
    assert destino.read_bytes() == antes


def test_erro_de_gravacao_apaga_o_arquivo_parcial(tmp_path, capsys, monkeypatch):
    async def ler():
        return [usuario(1)]

    def grava_pela_metade(dados, arquivo, **_):
        arquivo.write(HASH_FALSO)
        raise OSError("disco cheio")

    monkeypatch.setattr(exportar, "_ler_usuarios", ler)
    monkeypatch.setattr(exportar.json, "dump", grava_pela_metade)
    destino = tmp_path / "usuarios.json"
    assert exportar.main([str(destino)]) == 1
    assert not destino.exists()
    tela = capsys.readouterr()
    assert "argon2" not in tela.out + tela.err


def test_hash_do_almox_confere_na_producao():
    # parametros do PasswordHash.recommended() (pwdlib) do Almox+
    almox = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4, hash_len=32, salt_len=16)
    gerado = almox.hash("senha de teste não real 1")
    assert verify_password("senha de teste não real 1", gerado) is True
    assert verify_password("senha de teste errada", gerado) is False
