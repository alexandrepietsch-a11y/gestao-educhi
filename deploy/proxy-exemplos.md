# Exemplos de proxy

O Gestão Educhi responde só dentro da VPS, em `127.0.0.1:8010`. Quem recebe o acesso da internet,
com HTTPS, é o proxy que a VPS já usa. Só se **acrescenta** um bloco novo para o endereço do Educhi;
os blocos dos outros sites não são tocados. Troque `ENDERECO` pelo endereço escolhido.

## Nginx

Arquivo novo, por exemplo `/etc/nginx/sites-available/educhi`, com link em `sites-enabled`:

```nginx
server {
    listen 80;
    server_name ENDERECO;
    client_max_body_size 10m;

    location / {
        proxy_pass http://127.0.0.1:8010;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
}
```

Depois: `nginx -t` (confere sem aplicar), `systemctl reload nginx` (aplica sem derrubar os outros sites)
e `certbot --nginx -d ENDERECO` para o HTTPS.

Para desfazer: apagar o link em `sites-enabled` e `systemctl reload nginx`.

## Caddy

Acrescentar ao Caddyfile:

```
ENDERECO {
    reverse_proxy 127.0.0.1:8010
}
```

O Caddy cuida do HTTPS sozinho. Para desfazer: remover o bloco e recarregar.

## Traefik (comum quando a VPS roda n8n em Docker)

Não se mexe no Traefik. Cria-se um arquivo `docker-compose.override.yml` ao lado do `docker-compose.yml`
do Educhi, ligando o serviço à rede do Traefik. Os nomes da rede, do entrypoint e do certresolver
vêm da consulta da VPS:

```yaml
services:
  educhi:
    networks: [default, proxy]
    labels:
      - traefik.enable=true
      - traefik.docker.network=NOME_DA_REDE_DO_TRAEFIK
      - traefik.http.routers.educhi.rule=Host(`ENDERECO`)
      - traefik.http.routers.educhi.entrypoints=websecure
      - traefik.http.routers.educhi.tls.certresolver=NOME_DO_CERTRESOLVER
      - traefik.http.services.educhi.loadbalancer.server.port=8000
networks:
  proxy:
    name: NOME_DA_REDE_DO_TRAEFIK
    external: true
```

Para desfazer: apagar o arquivo override e rodar `docker compose up -d`.
