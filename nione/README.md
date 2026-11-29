# Serviços do Nione

O serviço `gols` usa o WebSocket e a API REST da GOAL API para gols e assistências. Ele também cadastra as partidas da Premier League inglesa da data de Brasília, inclusive jogos em andamento que acabaram de entrar na lista. A seleção manual das demais competições continua no volume `nione_estado`. Uma partida cadastrada em andamento começa com o placar oficial daquele momento.

Por padrão, o remetente publica gols da GOAL API e atualiza o autor, a assistência e eventuais correções na mesma mensagem. As consultas e os avisos dos sites ficam pausados, inclusive ao cadastrar novas partidas.

O serviço opcional `sites` acompanha ge, ESPN, Terra, SBT Sports e o feed de lances da ESPN. No modo com lances, os coletores consultam cada partida a cada dez segundos, gravam as observações no banco compartilhado e o remetente prioriza as marcações de pênalti ainda pendentes. Ao reativar, a fila de gols permanece íntegra e os novos avisos dos sites passam a valer a partir da retomada.

A página de narração da ESPN é consultada em paralelo ao resumo e ao feed de lances. A primeira observação de cada marcação registra a fonte, o horário da leitura, o relógio do lance e o placar. Na Bundesliga, o coletor também confere a narração oficial da liga.

A marcação explícita de pênalti pode gerar um aviso assim que a fonte a publicar, mesmo que a cobrança depois seja defendida. A tentativa de cobrança, o gol de pênalti e uma decisão de VAR ainda em análise não geram uma nova marcação. Se a primeira atualização disponível já trouxer a cobrança, a janela do aviso ao vivo pode ter terminado.

Com partidas em andamento e o WebSocket fora do ar, uma consulta conjunta verifica os jogos selecionados. As tentativas adicionais dependem do saldo diário da GOAL API. A agenda da Premier League é verificada a cada duas horas e também aproveita partidas já presentes no feed.

Se o emissor de tokens temporários da GOAL API falhar, o serviço pode autenticar sua conexão ao vivo pelo método de servidor da própria GOAL API.

Gols novos e marcações pendentes têm prioridade sobre a edição de legendas. Se uma edição falhar temporariamente, o remetente pode atender o próximo gol enquanto aguarda a nova tentativa de edição. O banco registra a primeira leitura de um gol, a primeira tentativa de envio e o horário retornado pelo Telegram.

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
docker compose logs --tail 60 gols
```

Para retomar o modo com lances, execute `NIONE_LANCES=1 docker compose --profile lances up -d`. Para voltar ao modo só gols, execute `docker compose --profile lances stop sites` e `NIONE_LANCES=0 docker compose up -d gols`.

Se a implantação falhar, execute `docker compose down`, recoloque o nome `nione-alertas-telegram` no contêiner anterior e inicie-o. Para testes locais da fila, dos textos de marcação e do cadastro do Hull City, execute `python3 -m unittest -v` neste diretório. Os testes simulam as entradas e não publicam no canal.
