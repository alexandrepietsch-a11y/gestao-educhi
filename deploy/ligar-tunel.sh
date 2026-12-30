#!/bin/bash
# Pede a credencial do túnel (sem mostrar), guarda em .env.tunel (modo 600) e liga o túnel isolado.
# Uso na VPS: bash /opt/educhi/deploy/ligar-tunel.sh   (pode ser repetido sem problema)
cd "$(dirname "$0")/.." || exit 1
while true; do
  echo
  read -rsp 'COLE AQUI O COMANDO COPIADO DA CLOUDFLARE E APERTE ENTER (nada aparece na tela): ' linha || exit 1
  echo
  codigo=$(printf %s "$linha" | tr -d '\r\n' | grep -o 'eyJ[A-Za-z0-9+/_=-]*' | head -1)
  total=${#linha}
  case "$linha" in *'**'*) mascarado=sim ;; *) mascarado=nao ;; esac
  unset linha
  [ "${#codigo}" -ge 100 ] && break
  echo "Nada foi gravado. Recebi $total caracteres; código com ${#codigo} caracteres; com asteriscos: $mascarado."
  if [ "$total" -eq 0 ]; then echo 'A colagem não chegou ao terminal: tente Ctrl+Shift+V, ou o botão direito do mouse e Colar.'
  elif [ "$mascarado" = sim ]; then echo 'Foi copiado o texto escondido por asteriscos: use o botão de copiar da Cloudflare, sem selecionar com o mouse.'
  else echo 'O que foi colado não é o comando da Cloudflare: copie de novo pelo botão e cole outra vez.'; fi
done
rm -f .env.tunel
(umask 077; printf 'TUNNEL_TOKEN=%s\n' "$codigo" > .env.tunel)
unset codigo
docker compose -f docker-compose.yml -f docker-compose.tunel.yml up -d 2>&1 | tail -6
echo 'PRONTO: pode avisar no chat.'
