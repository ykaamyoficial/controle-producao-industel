"""Compara o cadastro do desktop com o da API usando amostras reais (portao da paridade, F4d-T6).

    python scripts/conferir_paridade_importacao.py --pdfs <pasta> --numeros <arquivo.txt> --saida <relatorio.txt>

A tela mostra so totais. O relatorio tem dados de cliente e por isso fica fora de qualquer repositorio.
Nomus: o lado desktop usa a chave configurada neste computador; o lado servidor e a API de dev, que usa a
propria chave. O Nomus so recebe GET e nada e gravado. Saida 0 so sem diferenca, sem erro e com ao menos um igual
em PDFs e em numeros.
"""
from __future__ import annotations

import argparse
import getpass
import io
import json
import logging
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from api.app.core.client_version_middleware import CLIENT_VERSION_HEADER, MINIMUM_DESKTOP_VERSION  # noqa: E402
from api.app.modules.proposal_import.router import preparar_pdf  # noqa: E402
from app.services.nomus_api_client import NomusApiClient  # noqa: E402
from app.services.nomus_api_config import NomusApiConfigStore  # noqa: E402
from tests.paridade_importacao import cadastro_do_desktop, cadastro_nomus_do_desktop, diferencas  # noqa: E402

IGUAL, DIFERENTE, RECUSADO, ERRO = "iguais", "diferentes", "recusados pelos dois", "erros"
# A API usa o mesmo codigo para recusa e para chave, 429, timeout e 5xx: so estas mensagens sao recusa da proposta.
RECUSAS = (
    "Nenhuma proposta Nomus encontrada",
    "Mais de um pedido Nomus",
    "O pedido retornado nao corresponde",
    "O pedido Nomus nao retornou itens",
)


def cliente_do_desktop():
    store = NomusApiConfigStore()
    # Do codigo-fonte nao sao os arquivos do desktop instalado: confira antes de aprovar o portao.
    print(f"Nomus do desktop: configuracao em {store.config_path}; chave em {store.secret_path}")
    return NomusApiClient(config_store=store)


class _Vigia:
    """Guarda a falha de consulta do lado desktop: sem isso ela passaria por "o desktop recusa"."""

    def __init__(self, cliente):
        self.cliente, self.falha = cliente, None

    def get(self, endpoint, params=None):
        try:
            return self.cliente.get(endpoint, params=params)
        except Exception as exc:
            self.falha = exc
            raise


def abrir_api(url: str):
    """Entra na API de dev e devolve `consultar(numero) -> (cadastro ou None, motivo da recusa)`."""
    if urlparse(url).hostname not in ("127.0.0.1", "localhost"):
        raise ValueError("A conferencia so usa a API de dev deste computador (127.0.0.1 ou localhost).")
    usuario = os.environ.get("PARIDADE_USUARIO") or input("Usuario da API de dev: ")
    senha = getpass.getpass("Senha: ")
    token = ""

    def enviar(caminho: str, corpo: dict) -> tuple[int, dict]:
        cabecalhos = {"Content-Type": "application/json", CLIENT_VERSION_HEADER: MINIMUM_DESKTOP_VERSION}
        if token:
            cabecalhos["Authorization"] = f"Bearer {token}"
        pedido = Request(f"{url.rstrip('/')}/api/v1{caminho}", data=json.dumps(corpo).encode(), headers=cabecalhos)
        try:
            with urlopen(pedido, timeout=180) as resposta:
                return resposta.status, json.load(resposta)
        except HTTPError as exc:
            return exc.code, json.load(exc)

    def entrar():
        nonlocal token
        token = ""
        status, dados = enviar("/auth/login", {"username": usuario, "password": senha})
        if status != 200:
            raise RuntimeError(f"A API de dev recusou o login (HTTP {status}).")
        token = dados["access_token"]

    def consultar(numero: str):
        status, dados = enviar("/proposals/import/nomus", {"identifier": numero})
        if status == 401:
            entrar()
            status, dados = enviar("/proposals/import/nomus", {"identifier": numero})
        if status == 200:
            return dados["cadastro"], ""
        erro = dados.get("error") or {}
        motivo = str(erro.get("message") or "")
        if erro.get("code") == "PROPOSAL_IMPORT_NOMUS_FAILED" and motivo.startswith(RECUSAS):
            return None, motivo
        raise RuntimeError(f"HTTP {status}: {motivo}")

    entrar()
    return consultar


def _comparar(desktop: dict | None, api: dict | None, motivo: str) -> tuple[str, list[str]]:
    if desktop is None and api is None:
        return RECUSADO, [f"API: {motivo}"]
    if desktop is None or api is None:
        return DIFERENTE, ["so o desktop recusa" if desktop is None else f"so a API recusa: {motivo}"]
    achadas = diferencas(desktop, api)
    return (DIFERENTE if achadas else IGUAL), achadas


def _pdf(path: Path) -> tuple[str, list[str]]:
    desktop = cadastro_do_desktop(path)
    try:
        api, motivo = preparar_pdf(path, path.name)["cadastro"], ""
    except ValueError as exc:
        api, motivo = None, str(exc)
    return _comparar(desktop, api, motivo)


def _numero(numero: str, cliente, consultar) -> tuple[str, list[str]]:
    vigia = _Vigia(cliente)
    desktop = cadastro_nomus_do_desktop(vigia, numero)
    if desktop is None and vigia.falha is not None:
        raise RuntimeError(f"consulta do desktop falhou: {vigia.falha}")
    api, motivo = consultar(numero)
    return _comparar(desktop, api, motivo)


def _item(nome: str, funcao, *args) -> tuple[str, str, list[str]]:
    # Leitores e dialogos podem escrever dados de cliente na tela.
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            situacao, linhas = funcao(*args)
    except Exception as exc:
        situacao, linhas = ERRO, [f"{type(exc).__name__}: {exc}"]
    return nome, situacao, linhas


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pdfs", type=Path, required=True)
    parser.add_argument("--numeros", type=Path, required=True)
    parser.add_argument("--saida", type=Path, required=True)
    parser.add_argument("--api", default="http://127.0.0.1:8001", help="API de dev (so neste computador)")
    args = parser.parse_args(argv)

    saida = args.saida.resolve()
    if saida.is_relative_to(RAIZ) or any((pasta / ".git").exists() for pasta in saida.parents):
        print("--saida tem dados de cliente: escolha uma pasta fora dos repositorios.", file=sys.stderr)
        return 2
    if not args.pdfs.is_dir() or not args.numeros.is_file() or not saida.parent.is_dir():
        print("Confira --pdfs (pasta), --numeros (arquivo) e a pasta de --saida.", file=sys.stderr)
        return 2

    pdfs = sorted(p for p in args.pdfs.iterdir() if p.suffix.lower() == ".pdf")
    linhas = args.numeros.read_text(encoding="utf-8-sig").splitlines()
    numeros = [linha.strip() for linha in linhas if linha.strip() and not linha.strip().startswith("#")]

    nivel = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        consultar = cliente = None
        if numeros:
            try:
                cliente, consultar = cliente_do_desktop(), abrir_api(args.api)
            except Exception as exc:
                print(f"Nao foi possivel preparar a consulta: {exc}", file=sys.stderr)
                return 2
        resultados = [_item(f"PDF {p.name}", _pdf, p) for p in pdfs]
        resultados += [_item(f"Numero {n}", _numero, n, cliente, consultar) for n in numeros]
    finally:
        logging.disable(nivel)

    totais = {nome: sum(r[1] == nome for r in resultados) for nome in (IGUAL, DIFERENTE, RECUSADO, ERRO)}
    resumo = [f"PDFs: {len(pdfs)}", f"numeros: {len(numeros)}", *(f"{nome}: {total}" for nome, total in totais.items())]
    detalhes = [f"\n[{situacao}] {nome}\n" + "\n".join(f"  {linha}" for linha in achadas)
                for nome, situacao, achadas in resultados if situacao != IGUAL]
    saida.write_text("\n".join([*resumo, *detalhes]) + "\n", encoding="utf-8")
    print("\n".join(resumo))
    # Cada fonte (PDF e numero) precisa de ao menos um igual: pasta vazia ou tudo recusado nao prova paridade.
    comparou = all(any(r[1] == IGUAL and r[0].startswith(fonte) for r in resultados) for fonte in ("PDF ", "Numero "))
    return 0 if comparou and not totais[DIFERENTE] and not totais[ERRO] else 1


if __name__ == "__main__":
    sys.exit(main())
