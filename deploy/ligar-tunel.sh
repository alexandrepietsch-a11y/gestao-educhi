#!/bin/bash
# Pede a credencial do túnel (sem mostrar), guarda em .env.tunel (modo 600) e liga o túnel isolado.
# Uso na VPS: bash /opt/educhi/deploy/ligar-tunel.sh   (pode ser repetido sem problema)
cd "$(dirname "$0")/.." || exit 1
while true; do
  echo
  read -rsp 'COLE AQUI O COMANDO COPIADO DA CLOUDFLARE E APERTE ENTER (nada aparece na tela): ' linha || exit 1
  echo
  codigo=$(printf %s "$linha" | grep -o 'eyJ[A-Za-z0-9_=-]*' | head -1)
  unset linha
  [ "${#codigo}" -ge 100 ] && break
  echo 'Código não encontrado: nada foi gravado. Copie de novo na Cloudflare e cole outra vez.'
done
rm -f .env.tunel
(umask 077; printf 'TUNNEL_TOKEN=%s\n' "$codigo" > .env.tunel)
unset codigo
docker compose -f docker-compose.yml -f docker-compose.tunel.yml up -d 2>&1 | tail -6
echo 'PRONTO: pode avisar no chat.'
