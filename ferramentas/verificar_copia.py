#!/usr/bin/env python3
"""Abre e verifica uma cópia da Educhi FORA do servidor. Precisa de Python 3 e do programa age 1.4.0 ou posterior.

Abre as cópias novas (chave pós-quântica) e as antigas (chave anterior), cada uma com a sua identidade.

Uso:
  python3 verificar_copia.py PACOTE.age --identidade ARQUIVO-DA-CHAVE --saida PASTA-NOVA --recibo RECIBO.json
  (cópia antiga, sem recibo: trocar --recibo ... por --sem-recibo)

Não envia nada. A chave não é lida por este programa: o caminho é entregue ao age.
O recibo mostra integridade, não autenticidade: quem controla o servidor pode fabricar pacote e recibo coerentes.
A recusa abaixo por caminho (/opt/educhi, /data) é só uma proteção extra. Não prova que a máquina é isolada.
"""
import argparse
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import zlib
from pathlib import Path

TABELAS = ["core_usuario", "core_cliente", "core_variante", "core_venta", "core_cuentacobrar", "core_cuentapagar",
           "core_contrato", "core_movimiento"]


def sha256(arquivo):
    h = hashlib.sha256()
    with open(arquivo, "rb") as entrada:
        for trozo in iter(lambda: entrada.read(1 << 20), b""):
            h.update(trozo)
    return h.hexdigest()


def parar(mensagem):
    print("FALHOU:", mensagem, file=sys.stderr)
    sys.exit(1)


def examinar(base):
    try:
        con = sqlite3.connect(base)
        try:
            estado = con.execute("PRAGMA integrity_check").fetchone()[0]
            existentes = {n for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            contagens = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABELAS if t in existentes}
        finally:
            con.close()
    except sqlite3.DatabaseError:
        parar("o conteúdo não é um banco de dados válido.")
    if estado != "ok" or not existentes:
        parar("o banco restaurado não passou na verificação.")
    return estado, len(existentes), contagens


def main():
    p = argparse.ArgumentParser()
    p.add_argument("pacote", type=Path)
    p.add_argument("--identidade", type=Path, required=True)
    p.add_argument("--saida", type=Path, required=True)
    grupo = p.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--recibo", type=Path)
    grupo.add_argument("--sem-recibo", action="store_true")
    a = p.parse_args()

    if Path("/opt/educhi").exists() or Path("/data/educhi.sqlite3").exists():
        parar("esta máquina parece ser o servidor. A chave privada não pode ser usada aqui.")
    os.umask(0o077)
    cifrado = sha256(a.pacote)
    recibo = None
    if a.recibo:
        recibo = json.loads(a.recibo.read_text())
        if recibo.get("sha256_cifrado") != cifrado:
            parar("o hash do pacote não confere com o recibo.")
    try:
        a.saida.mkdir(mode=0o700)
    except FileExistsError:
        parar("a pasta de saída já existe. Nada é sobrescrito.")
    compactada, base = a.saida / "copia.sqlite3.gz", a.saida / "educhi.sqlite3"
    r = subprocess.run(["age", "-d", "-i", str(a.identidade), "-o", str(compactada), str(a.pacote)], capture_output=True,
                       env={**os.environ, "AGE_PQC_REQUIRED": "ALLOW_ONLY_DECRYPT"})  # abre as antigas; nunca cifra com elas
    if r.returncode:
        parar("a chave não abriu o pacote, o pacote está danificado, ou o age é antigo (conferir: age --version).")
    if recibo and recibo.get("sha256_gzip") != sha256(compactada):
        parar("o conteúdo decifrado não confere com o recibo.")
    try:
        with gzip.open(compactada, "rb") as entrada, open(base, "xb") as saida:
            shutil.copyfileobj(entrada, saida)
    except (OSError, EOFError, zlib.error):
        parar("o conteúdo decifrado não é uma cópia compactada íntegra.")
    estado, tabelas, contagens = examinar(base)
    resultado = {"pacote": a.pacote.name, "sha256_cifrado": cifrado, "integridade_por_recibo": bool(recibo),
                 "autenticidade": "não verificada", "integrity_check": estado, "tabelas": tabelas,
                 "contagens": contagens}
    (a.saida / "resultado.json").write_text(json.dumps(resultado, indent=1))
    print(json.dumps(resultado, indent=1))
    print("ATENÇÃO: a pasta de saída contém os dados abertos. Proteger ou apagar depois da conferência.")


if __name__ == "__main__":
    main()
