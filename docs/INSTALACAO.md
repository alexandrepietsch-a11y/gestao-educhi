# Roteiro de instalação na VPS

A VPS já hospeda o site e as automações do consultório. Por isso a instalação segue uma ordem fixa:
primeiro só olhar, depois guardar uma cópia, e só então instalar, sempre de um jeito que dá para desfazer.
Cada etapa que altera a VPS só começa depois da aprovação do Dr Alexandre.

> **Depois que o túnel está ligado**, todo comando que sobe ou recria o sistema precisa incluir o arquivo dele.
> Sem isso, o contêiner perde a rede do túnel e o sistema sai do ar na internet. Definir a cada terminal aberto:
>
> ```bash
> cd /opt/educhi
> M="docker compose -f docker-compose.yml -f docker-compose.tunel.yml"
> [ -f /opt/educhi-privado/marca.yml ] && M="$M -f /opt/educhi-privado/marca.yml"
> ```
>
> Nunca usar `--remove-orphans`. Os comandos da etapa 3 valem só para a primeira instalação, antes do túnel.

## O que a instalação faz e o que não faz

Faz:
- cria uma pasta nova, `/opt/educhi`, com o código;
- cria dois contêineres Docker novos (`educhi-educhi-1` e `educhi-respaldo-1`) e um volume (`educhi_educhi-data`);
- acrescenta **um** bloco novo no proxy, só para o endereço do Educhi.

Não faz:
- não atualiza nem reinicia o sistema, o Docker ou os outros contêineres;
- não altera arquivos, bancos de dados ou configurações do site e das automações;
- não abre portas novas para a internet (o sistema escuta só em `127.0.0.1`).

Limites do Educhi, para nunca disputar recursos com o que já roda:
- memória: no máximo 400 MB para o sistema e 150 MB para a cópia de segurança;
- processador: no máximo 1 núcleo;
- disco: registros limitados a 30 MB por contêiner; cópias diárias guardadas por 30 dias
  (cada uma tem poucos MB; o banco inteiro de uma empresa deste tamanho fica em dezenas de MB).

## Etapa 0. Consulta somente leitura (não altera nada)

Rodar o script `deploy/consulta.sh` na VPS e guardar o resultado. Ele mostra: sistema, memória e disco livres,
versão do Docker, contêineres e portas em uso, qual proxy atende as portas 80 e 443 e o firewall.
Ele não mostra senhas nem o conteúdo de configurações.

Com o resultado se decide:
- se há memória e disco de sobra (mínimo: 1 GB de memória livre e 5 GB de disco livre);
- se a porta interna 8010 está livre (senão, usar outra em `EDUCHI_PORTA`);
- qual proxy a VPS usa, e portanto qual exemplo de `deploy/proxy-exemplos.md` vale;
- se o Docker e o plugin `docker compose` já estão instalados (se não estiverem, parar e combinar antes).

Resultado da etapa: um plano escrito, com os comandos exatos, para o Dr Alexandre aprovar.

## Etapa 1. Cópia de segurança antes de mexer

1. No painel da Hostinger: VPS → Snapshots e backups → **criar um snapshot**. É a forma de voltar a VPS
   inteira ao estado de antes, se algo der errado.
2. Guardar uma cópia da configuração atual do proxy (só o arquivo que vai receber o bloco novo).

## Etapa 2. Endereço

O sistema precisa de um endereço com HTTPS. Opções, da mais simples para a mais definitiva:
- um subdomínio de um domínio que o Dr Alexandre já tem (por exemplo `educhi.` + domínio);
- um domínio novo só para ferramentas técnicas;
- depois, o domínio próprio da Educhi.

No painel de DNS do domínio escolhido: criar um registro **A** do subdomínio apontando para o IP da VPS.
Isso não afeta os outros endereços do domínio.

Trocar de endereço depois é simples: mudar `EDUCHI_HOSTS` no `.env`, rodar `$M up -d --no-build`
e trocar o nome no bloco do proxy. Os dados não mudam. Durante a troca os dois endereços podem valer juntos.

## Etapa 3. Instalar o sistema

```bash
git clone -b claude/project-thread-8pn9v8 https://github.com/alexandrepietsch-a11y/gestao-educhi.git /opt/educhi
cd /opt/educhi
cp .env.example .env
nano .env                      # preencher: chave, endereço, senha do primeiro usuário
docker compose config -q       # confere o arquivo, sem iniciar nada
docker compose build           # constrói a imagem do Educhi (não toca nas outras)
docker compose up -d           # inicia os dois contêineres
docker compose ps              # os dois devem aparecer como "running", e o educhi como "healthy"
curl -sI -H 'X-Forwarded-Proto: https' http://127.0.0.1:8010/entrar/ | head -1    # deve responder 200
```

Até aqui o sistema está no ar só dentro da VPS; nada do que já existia foi tocado.

## Etapa 4. Ligar o endereço no proxy

Seguir o exemplo do proxy encontrado na etapa 0, em `deploy/proxy-exemplos.md`.
Sempre conferir a configuração antes de aplicar (`nginx -t`, por exemplo) e **recarregar**, nunca reiniciar.

## Etapa 5. Conferir

- Abrir `https://ENDERECO` no computador e no celular, entrar com o usuário do Milton e trocar a senha.
- Conferir que o site e as automações do consultório continuam funcionando.
- `docker stats --no-stream` para ver o uso de memória de todos os contêineres.
- No dia seguinte: `docker compose logs respaldo` deve mostrar "Copia guardada".

## Como desfazer

| O que desfazer | Comando | Efeito |
| --- | --- | --- |
| Tirar o sistema do ar, guardando os dados | `cd /opt/educhi && docker compose down` | Para e remove os dois contêineres. O volume com os dados fica. |
| Tirar o endereço | remover o bloco do proxy e recarregar | O endereço deixa de responder. Os outros sites não mudam. |
| Remover tudo, inclusive os dados | `docker compose down -v --rmi local` e apagar `/opt/educhi` | Não sobra nada do Educhi na VPS. **Apaga os dados**: só depois de baixar uma cópia. |
| Voltar a VPS inteira | restaurar o snapshot da etapa 1 no painel da Hostinger | Volta tudo ao estado de antes da instalação. |

## Cópias de segurança

- **Diária, automática:** o contêiner `respaldo` guarda uma cópia por dia dentro do volume, por 30 dias.
  Protege contra erro de uso (apagar algo sem querer), não contra a perda da VPS.
- **Fora da VPS, manual:** o administrador entra em "Copia de seguridad" na tela inicial e baixa uma cópia
  para o computador, pendrive ou Google Drive. Sugestão: uma vez por semana.
- **Fora da VPS, automática:** com `EDUCHI_AGE_PUBLICA` e `EDUCHI_EXTERNO_DESTINO` no `.env`, cada cópia diária é
  criptografada (age) e enviada (rclone), com um nome novo a cada envio e um recibo com hashes. Nada é apagado no
  destino, salvo com `EDUCHI_EXTERNO_APAGAR=1`. Se o envio falhar ou atrasar mais de 48 horas, aparece um aviso na tela
  inicial do administrador. A chave privada é criada e usada **fora da VPS** e nunca é colada nem digitada nela.
  A chave é pós-quântica (age 1.4.0): a pública começa com `age1pq1` e tem 1959 caracteres. Chave do formato antigo é
  recusada para cifrar; as cópias antigas continuam abrindo com a privada antiga, que precisa ser guardada.
  Com a privada no outro computador, a impressão digital para comparar é
  `age-keygen -y ARQUIVO-DA-CHAVE | tr -d '\n' | shasum -a 256`.
  Para abrir e conferir uma cópia, em outro computador: `python3 ferramentas/verificar_copia.py` (ver o início do arquivo).
  O recibo mostra integridade, não autenticidade.
  Para ligar: `bash deploy/ligar-copia.sh`, que pede só a chave pública. Ele não testa a restauração.
  A autorização usa um cliente OAuth do Google em modo Pessoal, com acesso só aos arquivos criados pelo próprio sistema.
- Os snapshots da Hostinger também cobrem o Educhi, junto com o resto da VPS.

Para restaurar uma cópia (o sistema fica parado alguns minutos):

```bash
cd /opt/educhi
docker compose stop
docker compose run --rm --no-deps educhi sh -c 'ls /data/respaldos'      # escolher a cópia
docker compose run --rm --no-deps educhi sh -c \
  'cp /data/educhi.sqlite3 /data/antes-de-restaurar.sqlite3 && rm -f /data/educhi.sqlite3-wal /data/educhi.sqlite3-shm \
   && gunzip -c /data/respaldos/NOME-DA-COPIA.sqlite3.gz > /data/educhi.sqlite3'
$M up -d --no-build     # M: ver o aviso no início
```

## Atualizar o sistema depois

```bash
cd /opt/educhi
docker tag "$(docker inspect educhi-educhi-1 --format '{{.Image}}')" educhi:anterior   # para poder voltar
git pull --ff-only
$M build educhi                                   # M: ver o aviso no início
$M up -d --no-build --no-deps educhi respaldo
```

Os dados ficam no volume e não são afetados. O sistema fica fora do ar por alguns segundos.
