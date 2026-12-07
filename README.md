# Monitor de Internet

Monitora continuamente a conexão de internet e a qualidade do Wi-Fi, no Windows e no Linux.

- Testa a conexão em intervalos de **0,1 s a 1 hora** (configurável).
- Registra **online/offline, latência, jitter e perda de pacotes**, e há quanto tempo está online.
- Mede também o **roteador**, para indicar a causa provável de cada queda
  (Wi-Fi, rede local/roteador ou operadora), e dispara sonda de saltos (**TTL=2 e TTL=3**)
  em quedas da operadora.
- Monitora **DNS, portal cativo e IPv6** (cartão **DNS e Rede**), detectando quando a internet
  parece conectada mas sites não abrem ou há tela de login (hotel/aeroporto).
- Registra o **Wi-Fi**: rede, ponto de acesso, sinal, velocidade do link, canal, banda e padrão,
  além de desconexões e trocas de ponto de acesso.
- **Teste de velocidade** (download, upload, latência ociosa e **latência sob carga / Bufferbloat**),
  automático em intervalos de 1 minuto a 24 horas ou sob demanda pelo botão "Medir agora"; usa
  os servidores da Cloudflare.
- **Gráficos ao vivo** com período selecionável e **explicações ao passar o mouse (*tooltips*)**
  em todos os medidores, gráficos e configurações.
- **Modo noturno**: tema claro, escuro ou seguindo o sistema (troca na hora).
- **Exporta para Excel** (.xlsx), com colunas de conexão e de Wi-Fi lado a lado.
- **Relatório em PDF** único, com seções de Internet e Wi-Fi; você escolhe o que entra
  (dados e/ou gráficos de cada seção).
- **Log técnico dos testes** (opcional no PDF): cada ping com alvo, resultado e código de
  resposta (por exemplo `11010 REQ_TIMED_OUT`), quedas, eventos de Wi-Fi e as requisições do
  teste de velocidade, em ordem cronológica, com os comandos equivalentes para repetir à mão.
  No PDF vão as 3000 linhas mais recentes; o log completo pode ser salvo ao lado em `.txt`.
- **Apagar dados**: em Configurações > Sistema e dados, recomeça do zero (mantém as
  configurações), com confirmação.
- **Notificações** de queda, de retorno e (opcional) de sinal de Wi-Fi fraco.
- Fica na **bandeja do sistema** e pode **iniciar junto com o sistema**.

Especificações completas e arquitetura: [docs/ESPECIFICACOES.md](docs/ESPECIFICACOES.md).

## Capturas de tela

Imagens geradas com dados de demonstração.

![Janela principal, tema claro](docs/img/principal-claro.png)

![Janela principal, modo noturno](docs/img/principal-escuro.png)

| Opções do relatório em PDF | Relatório em PDF |
|---|---|
| ![Opções do relatório em PDF](docs/img/exportar-pdf.png) | ![Primeira página do relatório](docs/img/relatorio-pdf.png) |

Log técnico no relatório, com os testes que deram errado em vermelho:

![Log técnico do relatório](docs/img/relatorio-log.png)

## Licença

Distribuído sob a [GNU GPL v3](LICENSE): você pode usar, estudar, modificar e redistribuir, e as
versões modificadas que forem distribuídas devem continuar sob a mesma licença.

## Usar no Windows

Execute `dist\MonitorInternet\MonitorInternet.exe`. A pasta `dist\MonitorInternet` inteira é o
aplicativo: pode ser copiada para qualquer lugar (por exemplo `C:\Programas\MonitorInternet`),
desde que os arquivos fiquem juntos.

Para iniciar com o Windows: **Configurações… > Sistema e dados > Iniciar junto com o sistema**.
Se mover a pasta depois, desmarque e marque a opção de novo para atualizar o caminho.

## Gerar o executável

Requer o [uv](https://docs.astral.sh/uv/).

Windows:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

Linux (em uma máquina Linux; gera `dist/MonitorInternet/MonitorInternet`):

```bash
bash packaging/build_linux.sh            # só gera
bash packaging/build_linux.sh --install  # gera e cria o atalho no menu de aplicativos
```

## Rodar a partir do código

```bash
uv sync
uv run python -m netmonitor
```

Opções: `--minimized` (abre só na bandeja) e `--theme light|dark`.

## Testes

```bash
uv run pytest                      # testes automatizados: motores, exportação e interface
python3 tests/linux_check.py       # no Linux: ping sem root, roteador, Wi-Fi, início automático
uv run python tests/make_demo.py <pasta>   # gera um Excel e um PDF de exemplo
```

## Como as medições funcionam

- **Ping**: ICMP, sem exigir administrador (API nativa no Windows; socket ICMP sem privilégio
  no Linux). Se o ICMP não estiver disponível, usa o tempo de conexão TCP.
- **Online/offline**: a cada ciclo todos os alvos são testados; a conexão conta como online se
  ao menos um responder. A latência do ciclo é a média dos alvos que responderam.
- **Queda**: registrada quando nenhum alvo responde pelo tempo configurado (padrão 2 s) **e**
  uma conexão TCP de confirmação também falha. Assim, redes que bloqueiam ou limitam pings não
  geram quedas falsas: nesse caso o estado fica "Instável", com perda de pacotes.
- **Perda de pacotes**: pings sem resposta dividido por pings enviados.
- **Jitter**: calculado individualmente por alvo (diferença entre respostas consecutivas do mesmo
  IP) e depois tirada a média, evitando oscilações artificiais quando um dos alvos perde pacotes.
- **Causa provável e sonda de saltos (TTL)**: Wi-Fi desconectado; roteador sem resposta (rede
  local); roteador responde mas a internet não (operadora); ou indeterminada, quando o roteador
  não responde a ping. Em quedas da operadora, o app dispara sondas com `TTL=2` e `TTL=3` e
  registra no log técnico qual salto respondeu após o roteador.
- **DNS, portal cativo e IPv6**: testa periodicamente a resolução de nomes (DNS), verifica portal
  cativo (`HTTP 204`) ao trocar de Wi-Fi ou em suspeita de bloqueio, e testa a conectividade IPv6
  em paralelo (ICMPv6 nativo com TCP como alternativa). Falha de DNS ou portal cativo marca o
  estado como "Instável".
- **Velocidade da internet**: mede latência ociosa, download, upload e **latência sob carga
  (Bufferbloat)** com 4 conexões paralelas por 6 s em cada sentido, usando no máximo cerca de
  100 MB por sentido. É diferente da *velocidade do link* do Wi-Fi (Recepção/Transmissão), que é
  a taxa entre o computador e o roteador. O teste automático vem desligado (Configurações >
  Velocidade), porque gasta dados; é adiado enquanto a internet estiver fora do ar.
- **Wi-Fi**: lido uma vez por segundo (configurável). No Windows 11 recente a leitura do Wi-Fi
  depende dos Serviços de localização; se estiverem desligados, o app mostra como ativar.

## Dados

- Windows: `%LOCALAPPDATA%\MonitorInternet` (banco e registro) e `%APPDATA%\MonitorInternet`
  (configurações).
- Linux: `~/.local/share/monitor-internet` e `~/.config/monitor-internet`.

As medições detalhadas ficam pelo prazo configurado (padrão 7 dias). Os resumos por minuto ficam
para sempre e bastam para gráficos e relatórios de períodos antigos. A 0,1 s são cerca de
860 mil medições por dia.

## Limitações conhecidas

- Os alvos principais da conexão usam IPv4; a conectividade IPv6 é testada em paralelo como
  indicador de saúde (ICMPv6 nativo ou TCP).
- Com intervalos abaixo de 1 s, servidores públicos (como 1.1.1.1 e 8.8.8.8) podem limitar as
  respostas, o que aparece como perda de pacotes. Para medições muito frequentes, prefira o
  roteador ou um servidor próprio como alvo.
- Linux: o ícone na bandeja depende do ambiente gráfico. No GNOME é preciso a extensão
  "AppIndicator and KStatusNotifierItem Support". A leitura do Wi-Fi usa `iw` ou `nmcli`.
- O build para Linux precisa ser gerado em uma máquina Linux.
