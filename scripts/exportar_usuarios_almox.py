"""Exporta os usuarios da producao (com o hash da senha) para a importacao no Almox+.

So le o banco (DATABASE_URL, como a API). O arquivo gerado tem hashes de senha: grave sempre fora
de repositorio, copie so o necessario e apague depois de importar. Na tela saem apenas o total e o
caminho.

Uso local:
    python scripts/exportar_usuarios_almox.py <pasta fora do repositorio>/usuarios.json

Uso no conteiner de producao (a imagem da API nao copia scripts/):
    docker compose -f docker-compose.prod.yml cp scripts/exportar_usuarios_almox.py api:/tmp/
    docker compose -f docker-compose.prod.yml exec -e PYTHONPATH=/app api python /tmp/exportar_usuarios_almox.py /tmp/usuarios.json
    docker compose -f docker-compose.prod.yml cp api:/tmp/usuarios.json <pasta fora do repositorio>
    docker compose -f docker-compose.prod.yml exec api rm /tmp/usuarios.json
Depois de importar no Almox+, apague a exportacao da pasta fora do repositorio, e toda outra copia.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select

from api.app.database.session import dispose_engine, get_sessionmaker
from api.app.modules.auth.models import User

CAMPOS = ("id", "username", "display_name", "email", "active", "is_superuser", "password_hash")


def montar_exportacao(usuarios: Iterable[User], gerado_em: datetime) -> dict:
    return {
        "gerado_em": gerado_em.isoformat(),
        "usuarios": [
            {campo: getattr(u, campo) for campo in CAMPOS} for u in sorted(usuarios, key=lambda u: u.id)
        ],
    }


def validar_destino(destino: Path) -> Path:
    destino = destino.resolve()
    if destino.exists():
        raise ValueError(f"O arquivo ja existe: {destino}")
    if any((pasta / ".git").exists() for pasta in destino.parents):
        raise ValueError(f"Destino dentro de um repositorio Git: {destino}")
    return destino


async def _ler_usuarios() -> list[User]:
    fabrica = get_sessionmaker()
    if fabrica is None:
        raise ValueError("DATABASE_URL nao configurada.")
    try:
        async with fabrica() as session:
            return list(await session.scalars(select(User)))
    finally:
        await dispose_engine()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Exporta os usuarios da producao para o Almox+.")
    parser.add_argument("saida", type=Path, help="arquivo .json novo, fora de repositorio")
    args = parser.parse_args(argv)
    try:
        destino = validar_destino(args.saida)
        dados = montar_exportacao(asyncio.run(_ler_usuarios()), datetime.now(timezone.utc))
        # 0o600: no conteiner so o dono do processo le os hashes
        arquivo = open(destino, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600))
        try:
            with arquivo:
                json.dump(dados, arquivo, ensure_ascii=False, indent=2)
        except BaseException:
            destino.unlink(missing_ok=True)  # pela metade ainda tem hashes
            raise
    except (ValueError, OSError) as erro:
        print(erro, file=sys.stderr)
        return 1
    print(f"{len(dados['usuarios'])} usuarios exportados para {destino}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
