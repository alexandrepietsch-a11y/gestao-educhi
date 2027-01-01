#!/bin/bash
# Liga a cópia externa criptografada no Google Drive. Pode ser repetido: continua de onde parou.
# Uso na VPS: bash /opt/educhi/deploy/ligar-copia.sh [--trocar-chave]
# Este servidor só conhece a chave PÚBLICA. A privada é criada e usada em outro computador, nunca aqui.
# A restauração NÃO é testada aqui: use ferramentas/verificar_copia.py fora do servidor.
set +x
cd "$(dirname "$0")/.." || exit 1
C="docker compose -f docker-compose.yml -f docker-compose.tunel.yml"
[ -f /opt/educhi-privado/marca.yml ] && C="$C -f /opt/educhi-privado/marca.yml"
passo() { $C run --rm -T --no-deps respaldo python manage.py copia_externa "$1" 2>&1; }
interno() { $C run --rm -T --no-deps respaldo "$@"; }
gravar() { # gravar NOME VALOR no .env, sem mexer no resto
  local novo; novo=$(umask 077; mktemp .env.XXXXXX) || return 1
  { grep -v "^$1=" .env; printf '%s=%s\n' "$1" "$2"; } > "$novo" && mv "$novo" .env
}
ler() { sed -n "s/^$1=//p" .env | tail -1; }
digital() { printf %s "$1" | sha256sum | cut -c1-64; }
recusar_privada() { # encerra antes de enviar o texto a qualquer programa
  case "${1^^}" in *AGE-SECRET-KEY*)
    echo; echo 'RECUSADO: isso e uma chave PRIVADA. Nada foi gravado nem enviado.'
    echo 'Ela passou por este terminal: trate-a como exposta e avise o responsavel.'; exit 1 ;;
  esac
}

estado=$(passo estado </dev/null | tail -1)
case "$estado" in sin-cliente|sin-permiso|listo) ;; *) echo "Não consegui preparar: $estado"; exit 1 ;; esac

while [ "$estado" = sin-cliente ]; do
  echo; read -rsp '1) COLE O ID DO CLIENTE E APERTE ENTER (nada aparece): ' id || exit 1
  recusar_privada "$id"
  echo; read -rsp '2) COLE A CHAVE SECRETA DO GOOGLE E APERTE ENTER (nada aparece): ' segredo || exit 1
  recusar_privada "$segredo"
  echo; echo 'Conferindo...'
  if saida=$(printf '%s\n%s\n' "$id" "$segredo" | passo cliente); then estado=sin-permiso; echo 'Recebido.'; else echo "Nada foi gravado. $saida" | tail -1; fi
  unset id segredo
done

while [ "$estado" = sin-permiso ]; do
  saida=$(passo enlace </dev/null)
  verificador=$(printf '%s\n' "$saida" | tail -2 | head -1); link=$(printf '%s\n' "$saida" | tail -1)
  echo; echo 'ENDERECO DE AUTORIZACAO:'; echo "$link"
  echo; read -rsp '3) COLE O ENDERECO DA PAGINA QUE NAO ABRIU (127.0.0.1) E APERTE ENTER (nada aparece): ' volta || exit 1
  recusar_privada "$volta"
  echo; echo 'Conferindo...'
  if saida=$(printf '%s\n%s\n' "$verificador" "$volta" | passo autorizar); then estado=listo; echo "Drive autorizado. $saida"; else printf '%s\n' "$saida" | tail -1; fi
  unset volta verificador
done

anterior=$(ler EDUCHI_AGE_PUBLICA)
publica=$anterior
trocar=nao
[ "${1:-}" = --trocar-chave ] && trocar=sim
case "$anterior" in age1pq1*) ;; *) trocar=sim ;; esac   # sem chave, ou chave do formato antigo: precisa de uma nova
if [ "$trocar" = sim ]; then
  echo; echo 'No OUTRO computador, a chave e criada e guardada. Aqui vai so a parte publica:'
  echo 'comeca com age1pq1, tem 1959 caracteres e cabe em uma linha so.'
  read -rsp '4) COLE A CHAVE PUBLICA E APERTE ENTER (nada aparece): ' colada || exit 1
  recusar_privada "$colada"
  echo
  publica=$(printf '%s\n' "$colada" | passo destinatario | tail -1)
  unset colada
  case "$publica" in age1pq1*) ;; *) echo "$publica"; exit 1 ;; esac
fi
echo; echo "Chave publica: ${publica:0:20}...${publica: -12} (${#publica} caracteres)"
echo "Impressao digital (SHA-256): $(digital "$publica")"
[ -n "$anterior" ] && [ "$anterior" != "$publica" ] && \
  echo "Havia outra chave. GUARDE a privada dela: as copias antigas so abrem com ela. Anterior: ${anterior:0:20}...${anterior: -12}"
read -rp 'A impressao digital e IGUAL a mostrada no outro computador? (sim/nao): ' ok || exit 1
[ "$ok" = sim ] || { echo 'Nada foi mudado na chave.'; exit 1; }

destino=$(ler EDUCHI_EXTERNO_DESTINO)
[ -n "$destino" ] || destino=drive:Educhi-copias
gravar EDUCHI_AGE_PUBLICA "$publica" && gravar EDUCHI_EXTERNO_DESTINO "$destino" || exit 1
echo 'Enviando uma cópia ao destino...'
interno python manage.py respaldo </dev/null 2>&1 | tail -3 | cut -c1-400
if [ "${PIPESTATUS[0]}" -ne 0 ]; then
  gravar EDUCHI_AGE_PUBLICA "$anterior"
  echo 'O ENVIO FALHOU. A chave anterior foi mantida e os contêineres não foram recriados.'
  case "$anterior" in age1pq1*) ;; *) echo 'Sem uma chave nova (age1pq1), esta versão NÃO envia cópias para fora.' ;; esac
  exit 1
fi
$C up -d --no-build --no-deps educhi respaldo 2>&1 | tail -5
echo 'Envio feito. A restauração AINDA NÃO foi comprovada: fazer fora do servidor.'
echo 'FIM: pode avisar no chat.'
