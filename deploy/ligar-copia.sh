#!/bin/bash
# Liga a cópia externa criptografada no Google Drive e testa a restauração. Pode ser repetido: continua de onde parou.
# Uso na VPS: bash /opt/educhi/deploy/ligar-copia.sh
# A chave que abre as cópias aparece uma única vez, para ser guardada fora da VPS; aqui só fica a chave pública.
cd "$(dirname "$0")/.." || exit 1
C="docker compose -f docker-compose.yml -f docker-compose.tunel.yml"
passo() { $C run --rm -T --no-deps respaldo python manage.py copia_externa "$1" 2>&1; }
interno() { $C run --rm -T --no-deps respaldo "$@"; }
gravar() { # gravar NOME VALOR no .env, sem mexer no resto
  local novo; novo=$(umask 077; mktemp .env.XXXXXX) || return 1
  { grep -v "^$1=" .env; printf '%s=%s\n' "$1" "$2"; } > "$novo" && mv "$novo" .env
}

estado=$(passo estado </dev/null | tail -1)
case "$estado" in sin-cliente|sin-permiso|listo) ;; *) echo "Não consegui preparar: $estado"; exit 1 ;; esac

while [ "$estado" = sin-cliente ]; do
  echo; read -rsp '1) COLE O ID DO CLIENTE E APERTE ENTER (nada aparece): ' id || exit 1
  echo; read -rsp '2) COLE A CHAVE SECRETA E APERTE ENTER (nada aparece): ' segredo || exit 1
  echo; echo 'Conferindo...'
  if saida=$(printf '%s\n%s\n' "$id" "$segredo" | passo cliente); then estado=sin-permiso; echo 'Recebido.'; else echo "Nada foi gravado. $saida" | tail -1; fi
  unset id segredo
done

while [ "$estado" = sin-permiso ]; do
  saida=$(passo enlace </dev/null)
  verificador=$(printf '%s\n' "$saida" | tail -2 | head -1); link=$(printf '%s\n' "$saida" | tail -1)
  echo; echo 'ENDERECO DE AUTORIZACAO:'; echo "$link"
  echo; read -rsp '3) COLE O ENDERECO DA PAGINA QUE NAO ABRIU (127.0.0.1) E APERTE ENTER (nada aparece): ' volta || exit 1
  echo; echo 'Conferindo...'
  if saida=$(printf '%s\n%s\n' "$verificador" "$volta" | passo autorizar); then estado=listo; echo "Drive autorizado. $saida"; else printf '%s\n' "$saida" | tail -1; fi
  unset volta verificador
done

if grep -q '^EDUCHI_AGE_PUBLICA=age1' .env; then
  publica=$(sed -n 's/^EDUCHI_AGE_PUBLICA=//p' .env)
else
  chave=$(interno age-keygen 2>/dev/null </dev/null | grep '^AGE-SECRET-KEY-') || { echo 'Não consegui criar a chave.'; exit 1; }
  publica=$(printf '%s\n' "$chave" | interno age-keygen -y - 2>/dev/null)
  case "$publica" in age1*) ;; *) echo 'Não consegui criar a chave.'; exit 1 ;; esac
  read -rp '4) VOU MOSTRAR A CHAVE QUE ABRE AS COPIAS. Aperte Enter quando estiver pronto para guarda-la: ' _ || exit 1
  tput smcup; clear
  echo 'CHAVE QUE ABRE AS COPIAS (guarde agora; nao mande no chat):'; echo; echo "$chave"; echo
  read -rp 'Depois de guardar, aperte Enter: ela some da tela. ' _
  clear; tput rmcup; clear
  unset chave
fi

while true; do
  echo; read -rsp '5) COLE A CHAVE QUE VOCE GUARDOU E APERTE ENTER (nada aparece): ' colada || exit 1
  echo
  colada=$(printf %s "$colada" | grep -o 'AGE-SECRET-KEY-[A-Z0-9]*' | head -1)
  [ -n "$colada" ] && [ "$(printf '%s\n' "$colada" | interno age-keygen -y - 2>/dev/null)" = "$publica" ] && break
  unset colada
  echo 'Essa não é a chave certa. Copie de novo de onde guardou. (Se não guardou, aperte Ctrl+C e comece outra vez.)'
done

gravar EDUCHI_AGE_PUBLICA "$publica" && gravar EDUCHI_EXTERNO_DESTINO drive:Educhi-copias || exit 1
echo 'Chave conferida. Enviando a primeira cópia ao Drive...'
if interno python manage.py respaldo </dev/null 2>&1 | tail -3 | cut -c1-400 && [ "${PIPESTATUS[0]}" -eq 0 ]; then
  echo 'Baixando do Drive e testando a restauração...'
  printf '%s\n' "$colada" | passo probar | tail -1
fi
unset colada
$C up -d 2>&1 | tail -5
echo 'FIM: pode avisar no chat.'
