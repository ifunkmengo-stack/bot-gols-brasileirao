# Serviços do Nione

O serviço `gols` usa o WebSocket e a API REST da GOAL API para gols e assistências. Ele também cadastra as partidas da Premier League inglesa da data de Brasília, inclusive jogos em andamento que acabaram de entrar na lista. A seleção manual das demais competições continua no volume `nione_estado`. Uma partida cadastrada em andamento começa com o placar oficial daquele momento.

O serviço `sites` acompanha ge, ESPN, Terra e SBT Sports e o feed de lances da ESPN. Cada combinação de site e partida tem sua própria consulta. A cadência de dez segundos e o tratamento de expulsões e impedimentos vêm dos leitores da imagem do bot. Os coletores entregam os lances ao banco compartilhado. O serviço de gols mantém o único remetente do Telegram, dá prioridade às marcações de pênalti ainda pendentes e verifica os recibos de entrega. O coletor de sites funciona sem a chave da GOAL API e sem o token do canal.

A marcação explícita de pênalti pode gerar um aviso assim que a fonte a publicar, mesmo que a cobrança depois seja defendida. A tentativa de cobrança, o gol de pênalti e uma decisão de VAR ainda em análise não geram uma nova marcação. Se a primeira atualização disponível já trouxer a cobrança, a janela do aviso ao vivo pode ter terminado.

Se o Telegram interromper o envio de um gol antes de retornar o ID, o remetente confere o histórico público do canal. Uma publicação identificada recebe o recibo correspondente. Quando o histórico comprova que o gol ficou sem publicação, ele volta à fila mesmo que nenhuma outra partida tenha marcado. Se a consulta for inconclusiva, o bot tenta conferir novamente.

## Implantação no servidor do bot

A base deste complemento é a imagem local `nione-goalbot:recibos-20261129`, que contém os leitores, as regras e o formatador em uso. Execute os comandos neste diretório, no host que tem essa imagem e os volumes `nione_config` e `nione_estado`. Antes da troca, compile a imagem e confirme o destino já configurado. A compilação valida a compatibilidade do código da imagem.

```sh
export TELEGRAM_CHAT_ID="$(docker inspect nione-alertas-telegram --format '{{range .Config.Env}}{{println .}}{{end}}' | sed -n 's/^TELEGRAM_CHAT_ID=//p')"
docker compose build gols
docker run --rm --network none --entrypoint python nione-gols-e-sites:local -c 'import bot, fontes, premier, site_queue, sites'
```

Para a troca, pare o processo existente e guarde o contêiner anterior para retorno. Mantenha um só remetente ligado ao canal. Use os mesmos volumes e as configurações de proxy do ambiente anterior.

```sh
docker stop nione-alertas-telegram
docker rename nione-alertas-telegram nione-alertas-anterior
docker compose up -d
docker compose ps
docker compose logs --tail 60 gols sites
```

Se a implantação falhar, execute `docker compose down`, recoloque o nome `nione-alertas-telegram` no contêiner anterior e inicie-o. Para testes locais da fila, dos textos de marcação e do cadastro do Hull City, execute `python3 -m unittest -v` neste diretório. Os testes simulam as entradas e não publicam no canal.
