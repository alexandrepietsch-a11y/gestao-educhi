#!/usr/bin/env bash
# Consulta SOMENTE LEITURA da VPS, para planejar a instalação do Gestão Educhi.
# Não instala, não altera, não reinicia e não apaga nada. Só mostra informações.
# Não mostra senhas nem o conteúdo de arquivos de configuração.
# Uso:  bash consulta.sh
set -u
secao() { printf '\n===== %s =====\n' "$1"; }
tem() { command -v "$1" >/dev/null 2>&1; }

secao "Sistema"
( . /etc/os-release 2>/dev/null && echo "$PRETTY_NAME" ); uname -m; uptime

secao "Memória"
free -h

secao "Disco"
df -h -x tmpfs -x devtmpfs -x overlay 2>/dev/null || df -h

secao "Processador"
echo "Núcleos: $(nproc)"

secao "Docker"
if tem docker; then
  docker --version
  docker compose version 2>/dev/null || echo "docker compose (plugin): não encontrado"
  echo "--- contêineres (nome, imagem, estado, portas) ---"
  docker ps -a --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}' 2>&1
  echo "--- redes ---"
  docker network ls 2>&1
  echo "--- uso de disco do Docker ---"
  docker system df 2>&1
  echo "--- uso de memória agora ---"
  docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}' 2>&1
else
  echo "Docker não está instalado."
fi

secao "Portas em uso (escutando)"
if tem ss; then ss -tlnH 2>/dev/null | awk '{print $4}' | sort -u; else echo "comando ss não encontrado"; fi
echo "--- quem usa as portas 80 e 443 ---"
(ss -tlnpH 2>/dev/null | grep -E ':(80|443)\s' ) || echo "(sem permissão para ver o processo, ou portas livres)"
echo "--- a porta 8010 (a que o Educhi usaria) está livre? ---"
if ss -tlnH 2>/dev/null | grep -qE ':8010\s'; then echo "OCUPADA: escolher outra em EDUCHI_PORTA"; else echo "livre"; fi

secao "Proxy / servidor web"
for s in nginx apache2 httpd caddy traefik; do
  if tem systemctl && systemctl list-unit-files 2>/dev/null | grep -q "^$s\.service"; then
    echo "$s (serviço do sistema): $(systemctl is-active $s 2>/dev/null)"
  fi
done
tem docker && docker ps --format '{{.Names}} {{.Image}}' 2>/dev/null | grep -Ei 'traefik|nginx|caddy|proxy' | sed 's/^/contêiner de proxy: /'
[ -d /etc/nginx/sites-enabled ] && { echo "--- sites do nginx (só os nomes) ---"; ls /etc/nginx/sites-enabled; }
[ -d /etc/nginx/conf.d ] && { echo "--- conf.d do nginx (só os nomes) ---"; ls /etc/nginx/conf.d; }

secao "Firewall"
if tem ufw; then ufw status 2>&1 | head -20; else echo "ufw não encontrado"; fi

secao "Endereço da VPS"
hostname; hostname -I 2>/dev/null

secao "Fim"
echo "Nada foi alterado. Copie tudo o que apareceu acima e envie."
