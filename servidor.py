#!/usr/bin/env python3
"""Servidor local do Dig Dig Dig!: mostra o relatório em http://127.0.0.1:8777
e roda o buscador quando o botão "Dig" é apertado — na página local, ou na
página publicada, que leva ao workflow "Dig" do GitHub (.github/workflows/dig.yml).
O Mac confere a lista de execuções desse workflow a cada 75 s e roda a busca
quando aparece uma nova (repositorio= em publicacao.txt).

Atende só o próprio Mac (127.0.0.1) e só entrega o relatório, nunca os
arquivos privados da pasta."""
import datetime as dt
import json
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PASTA = Path(__file__).resolve().parent
LOG = PASTA / "logs" / "buscador.log"
ULTIMO = PASTA / "logs" / "gatilho-github.txt"  # última execução do workflow Dig já atendida
PROGRESSO = PASTA / "logs" / "progresso.json"  # buscar.py anota aqui em que busca está
PORTA = 8777
GITHUB = "https://api.github.com"
ESPERA = 75  # segundos entre conferências: sem login, o GitHub aceita 60 consultas por hora

estado = {"rodando": False, "inicio": None, "fim": None, "ok": None, "progresso": None}
trava = threading.Lock()


def ler_repositorio():
    """"dono/nome" do repositório onde está o workflow Dig."""
    for linha in (PASTA / "publicacao.txt").read_text(encoding="utf-8").splitlines():
        chave, _, valor = linha.partition("=")
        if chave.strip() == "repositorio":
            return valor.strip()
    return ""


def cavar():
    """Roda buscar.py até o fim, anotando o resultado em `estado`. Enquanto ele
    roda, repassa o andamento (progresso.json) para a página local, por `estado`."""
    LOG.parent.mkdir(exist_ok=True)
    PROGRESSO.unlink(missing_ok=True)
    visto = None
    with open(LOG, "a", encoding="utf-8") as log:
        log.write(f"\n--- Dig em {dt.datetime.now():%d/%m/%Y %H:%M:%S} ---\n")
        log.flush()
        processo = subprocess.Popen([sys.executable, str(PASTA / "buscar.py")], cwd=PASTA,
                                    stdout=log, stderr=subprocess.STDOUT)
        while processo.poll() is None:
            time.sleep(1)
            try:
                andamento = json.loads(PROGRESSO.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if andamento == visto:
                continue
            visto = andamento
            with trava:
                estado["progresso"] = andamento
    with trava:
        estado.update(rodando=False, fim=dt.datetime.now().isoformat(timespec="seconds"),
                      ok=processo.returncode == 0, progresso=None)


def pedir_dig():
    """Começa uma busca, se nenhuma estiver rodando."""
    with trava:
        if estado["rodando"]:
            return
        estado.update(rodando=True, inicio=dt.datetime.now().isoformat(timespec="seconds"),
                      fim=None, ok=None, progresso=None)
        threading.Thread(target=cavar, daemon=True).start()


def escutar():
    """Confere a cada 75 s as execuções do workflow Dig no GitHub. Uma execução
    mais nova que a última atendida vira uma busca; várias feitas enquanto o Mac
    dormia viram uma só. O repositório é público, então não precisa de senha;
    sem login o GitHub aceita 60 consultas por hora (até as respondidas com 304),
    daí o intervalo. Se o limite acabar, espera ele renovar."""
    etag = ""
    while True:
        repo = ler_repositorio()
        if not repo:
            time.sleep(60)
            continue
        url = f"{GITHUB}/repos/{repo}/actions/workflows/dig.yml/runs?event=workflow_dispatch&per_page=1"
        cabecalhos = {"Accept": "application/vnd.github+json", "User-Agent": "dig-dig-dig"}
        if etag:
            cabecalhos["If-None-Match"] = etag
        pedido = urllib.request.Request(url, headers=cabecalhos)
        try:
            with urllib.request.urlopen(pedido, timeout=30) as resposta:
                etag = resposta.headers.get("ETag", "")
                execucoes = json.load(resposta).get("workflow_runs", [])
            # sem nenhuma execução ainda, o ponto de partida é "0": a primeira já conta
            mais_nova = str(execucoes[0]["id"]) if execucoes else "0"
            atendida = ULTIMO.read_text().strip() if ULTIMO.exists() else ""
            if mais_nova != atendida:
                ULTIMO.parent.mkdir(exist_ok=True)
                ULTIMO.write_text(mais_nova)
                # na primeira vez só anota onde está, para não atender pedidos antigos
                if atendida and int(mais_nova) > int(atendida):
                    print(f"Dig pedido pelo GitHub ({dt.datetime.now():%d/%m %H:%M})", file=sys.stderr)
                    pedir_dig()
        except urllib.error.HTTPError as e:
            if e.code in (403, 429) and e.headers.get("X-RateLimit-Remaining") == "0":
                renova = int(e.headers.get("X-RateLimit-Reset", "0")) - time.time()
                print(f"GitHub: limite de consultas acabou; esperando {max(renova, 60) / 60:.0f} min", file=sys.stderr)
                time.sleep(max(renova, 60))
            elif e.code != 304:  # 304: nada novo
                print(f"GitHub: {e}; tentando de novo em 5 min", file=sys.stderr)
                time.sleep(300)
        except Exception as e:
            print(f"GitHub: {e}", file=sys.stderr)
        time.sleep(ESPERA)


class Pedido(BaseHTTPRequestHandler):
    def responder(self, codigo, corpo, tipo="application/json; charset=utf-8"):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        caminho = self.path.split("?")[0]
        if caminho == "/estado":
            with trava:
                return self.responder(200, json.dumps(estado).encode())
        # só as páginas do relatório: a atual, o Arquivo e os Digs arquivados
        if caminho in ("/", "/index.html"):
            caminho = "/index.html"
        if caminho == "/index.html" or caminho == "/arquivo.html" or re.fullmatch(r"/relatorios/vinil-[\d-]+\.html", caminho):
            pagina = PASTA / caminho.lstrip("/")
            if pagina.exists():
                return self.responder(200, pagina.read_bytes(), "text/html; charset=utf-8")
        if caminho == "/busca.json" and (PASTA / "busca.json").exists():
            return self.responder(200, (PASTA / "busca.json").read_bytes())
        self.responder(404, b"{}")

    def do_POST(self):
        # O cabeçalho próprio obriga outros sites a pedir permissão (CORS) antes,
        # o que este servidor nunca concede; só a própria página consegue disparar.
        if self.path != "/dig" or self.headers.get("X-Dig") != "1":
            return self.responder(403, b"{}")
        pedir_dig()
        with trava:
            self.responder(202, json.dumps(estado).encode())

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"Dig Dig Dig! em http://127.0.0.1:{PORTA}", file=sys.stderr)
    threading.Thread(target=escutar, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORTA), Pedido).serve_forever()
