# Monitor de Internet: especificações e arquitetura

Documento de referência do projeto (versão 1.0.0). Para instalar e usar, veja o
[README](../README.md).

## 1. Visão geral

Aplicativo de desktop para Windows e Linux que monitora continuamente a conexão de internet e o
Wi-Fi, guarda o histórico localmente e gera gráficos, planilhas e relatórios.

| Item | Valor |
|---|---|
| Linguagem | Python 3.11 ou superior |
| Interface | PySide6 (Qt 6); gráficos ao vivo com pyqtgraph |
| Armazenamento | SQLite em modo WAL |
| Exportação | openpyxl (Excel), reportlab e matplotlib (PDF) |
| Empacotamento | PyInstaller, em formato de pasta (*one-dir*) |
| Gerenciador de ambiente | uv |
| Testes | pytest e pypdf |
| Licença | GPL v3 |

Os dados ficam no computador. O app só acessa a rede para os pings, a resolução de nomes, a
confirmação por TCP e o teste de velocidade.

## 2. Recursos

### 2.1 Monitoramento da conexão
- Intervalo de 0,1 s a 1 hora e até 8 alvos (IP ou nome).
- Estado online, instável ou offline; latência, jitter, perda de pacotes e tempo online.
- Ping do roteador (gateway padrão), usado para indicar a causa provável das quedas.
- Pausar e retomar.

### 2.2 Wi-Fi
- Rede (SSID), ponto de acesso (BSSID), sinal em dBm e em %, velocidade do link (recepção e
  transmissão), canal, banda e padrão.
- Intervalo de leitura de 1 s a 10 min.
- Eventos: conectado, desconectado, troca de ponto de acesso e troca de rede.

### 2.3 Teste de velocidade
- Download, upload e latência, pelos servidores da Cloudflare.
- Automático (de 1 minuto a 24 horas, desligado por padrão) ou pelo botão "Medir agora".

### 2.4 Visualização
- Cartões com o estado atual, gráficos e abas de quedas, eventos de Wi-Fi e testes de velocidade.
- Períodos de 5 minutos a 30 dias, além de período personalizado.
- Tema claro, escuro ou seguindo o sistema.

### 2.5 Exportação
- **Excel:** níveis "todas as medições", "resumo por segundo" e "resumo por minuto"; aba de
  resumo, abas de dados (conexão e Wi-Fi lado a lado) e abas de eventos. Os dados são divididos
  em várias abas acima de 1 milhão de linhas.
- **PDF:** um único relatório, com cinco conteúdos selecionáveis: dados da internet, gráficos da
  internet, dados do Wi-Fi, gráficos do Wi-Fi e log técnico.

### 2.6 Log técnico
- Cada ping por alvo, com latência ou código de falha; quedas; eventos de Wi-Fi; registros do
  sistema (início e parada, DNS, roteador, confirmação por TCP) e passos do teste de velocidade.
- Cabeçalho com a configuração usada e comandos equivalentes (`ping`, `curl`).
- No PDF: só falhas e mudanças por padrão (os pings bem-sucedidos são opcionais), as 3000 linhas
  mais recentes e falhas em vermelho.
- Opção de salvar o log completo em `<nome>_log.txt`.

### 2.7 Integração com o sistema
- Ícone na bandeja com o estado, dica com latência e perda, e menu (abrir, pausar, exportar,
  configurações, sair).
- Início junto com o sistema, minimizado na bandeja.
- Instância única: abrir de novo traz a janela existente.
- Notificações de queda, retorno e, opcionalmente, sinal de Wi-Fi fraco.

### 2.8 Apagar dados
Em Configurações > Sistema e dados. Pede confirmação, apaga todo o histórico, compacta o banco,
mantém as configurações e reinicia o monitoramento (se estava pausado, continua pausado). É
recusado durante uma exportação.

## 3. Configurações

Salvas em `config.json`. Valores fora dos limites são ajustados na leitura
(`Settings.normalize`).

| Chave | Padrão | Limites ou opções |
|---|---|---|
| `interval_s` | 1 s | 0,1 a 3600 |
| `timeout_s` | 1 s | 0,05 a 10 |
| `targets` | 1.1.1.1, 8.8.8.8 | até 8 |
| `ping_method` | `auto` | `auto`, `icmp`, `tcp` |
| `monitor_gateway` | sim | |
| `outage_threshold_s` | 2 s | 0 a 600 |
| `stats_window_s` | 60 s | 5 a 3600 |
| `wifi_enabled` | sim | |
| `wifi_interval_s` | 1 s | 1 a 600 |
| `speedtest_enabled` | não | |
| `speedtest_interval_min` | 60 | 1 a 1440 |
| `theme` | `system` | `system`, `light`, `dark` |
| `raw_retention_days` | 7 | 1 a 3650 |
| `start_with_system` | não | |
| `start_minimized` | sim | |
| `close_to_tray` | sim | |
| `notify_outage` | sim | |
| `notify_after_s` | 5 s | 0 a 3600 |
| `notify_restore` | sim | |
| `notify_sound` | não | |
| `notify_weak_wifi` | não | |
| `weak_wifi_dbm` | -75 | -100 a -30 |
| `weak_wifi_after_s` | 30 s | 1 a 3600 |

## 4. Regras de medição

### 4.1 Ciclo de ping
- A cada intervalo, todos os alvos e o roteador são testados em paralelo. Os ciclos são
  processados em ordem, mesmo que terminem fora de ordem.
- Online: ao menos um alvo respondeu. O roteador não conta.
- Latência do ciclo: média dos alvos que responderam.
- Jitter: diferença absoluta de latência entre ciclos consecutivos.
- Perda: pings sem resposta divididos pelos enviados.
- Um nome não resolvido conta como perda (`NORESOLVE`).
- Um intervalo sem medições maior que `max(10 s, 5 × intervalo)` (suspensão ou mudança de
  relógio) encerra a queda em andamento e reinicia o tempo online.

### 4.2 Quedas
1. Nenhum alvo responde por `outage_threshold_s`.
2. Uma confirmação por conexão TCP (portas 443 e 53) também falha: a queda é registrada, contando
   desde a primeira falha.
3. Se o TCP responde, os pings estão sendo bloqueados: o estado fica "Instável" e não há queda.

O estado também fica "Instável" com ao menos 3 pings perdidos e perda de 5% ou mais na janela de
estatísticas.

### 4.3 Causa provável

| Causa | Quando |
|---|---|
| Wi-Fi desconectado | o Wi-Fi caiu durante a sequência de falhas |
| Rede local / roteador | não há rota padrão, ou o roteador também parou de responder |
| Operadora / internet | o roteador responde, mas os alvos não |
| Indeterminada | o roteador não é monitorado ou nunca respondeu a ping |

### 4.4 Notificações
- A queda é avisada após `notify_after_s`. Se ela terminar antes do aviso mas tiver durado ao
  menos esse tempo, sai um único aviso com o resumo.
- Sinal fraco: abaixo de `weak_wifi_dbm` por `weak_wifi_after_s`. Só volta a avisar depois de o
  sinal subir 3 dB acima do limite.

### 4.5 Teste de velocidade
- 6 requisições de latência (mediana, descartando a primeira).
- Download e upload com 4 conexões paralelas por 6 s cada, 1 s de aquecimento descartado e limite
  de cerca de 100 MB por sentido.
- A falha de uma etapa não descarta as outras.
- O teste automático é adiado em 30 s enquanto a internet está fora; o manual roda sempre.
- A agenda continua a partir do último teste gravado.

## 5. Arquitetura

### 5.1 Camadas

```
            ui/ (janela, gráficos, bandeja, diálogos)
                          │
                    app.py (AppController)
          ┌───────────────┼────────────────┐
  ConnectionMonitor   WifiMonitor     SpeedMonitor        notify.py
     │        │            │               │
   ping/  gateway.py     wifi/        speedtest.py
          └───────────────┼────────────────┘
                       db.py (SQLite)
                          │
        export_excel.py · export_pdf.py · log_export.py
```

Os motores não dependem de Qt. Eles avisam o controlador por listas de ouvintes, que o
`AppController` converte em sinais Qt para atualizar a interface com segurança entre threads.

### 5.2 Módulos (`src/netmonitor/`)

| Módulo | Responsabilidade |
|---|---|
| `__main__.py` | ponto de entrada, argumentos, registro de erros, instância única |
| `app.py` | controlador: liga motores, interface, exportação e configurações |
| `config.py` | `Settings` e caminhos de configuração e dados |
| `db.py` | esquema, migração, gravação, agregação, consultas e limpeza |
| `monitor.py` | agendamento dos pings, métricas, quedas e confirmação por TCP |
| `ping/` | `base` (interface e códigos), `windows` (`IcmpSendEcho`), `linux` (socket ICMP), `tcp` |
| `gateway.py` | roteador padrão (`GetBestRoute` ou `/proc/net/route`) |
| `wifi/` | `windows` (`wlanapi.dll`), `linux` (`iw`, `nmcli`, `/proc/net/wireless`) |
| `wifi_monitor.py` | leitura periódica e detecção de eventos |
| `speedtest.py`, `speed_monitor.py` | medição de velocidade e agendamento |
| `notify.py` | regras das notificações |
| `autostart.py` | registro do usuário (Windows) ou `~/.config/autostart` (Linux) |
| `summary.py`, `fmt.py` | linhas de resumo e formatação em português |
| `export_excel.py` | planilha em modo de escrita contínua |
| `export_pdf.py`, `report_charts.py` | relatório PDF e seus gráficos |
| `log_export.py` | log técnico em ordem cronológica |
| `ui/` | `main_window`, `charts`, `settings_dialog`, `export_dialog`, `tray`, `theme` |

### 5.3 Threads
- Interface (thread principal): atualiza o estado a cada 500 ms e as tabelas a cada 30 s.
- Conexão: um agendador, um gravador (a cada 1 s) e um conjunto de threads de ping (4 a 128).
- Wi-Fi: uma thread própria, que grava a cada 2 s.
- Velocidade: um agendador, com threads paralelas durante a medição.
- Exportação: uma thread em segundo plano, cancelável.

Mudanças em intervalo, alvos, método, roteador, limite de queda, janela de estatísticas, Wi-Fi ou
retenção reiniciam os motores.

## 6. Dados

### 6.1 Arquivos

| Sistema | Configuração (`config.json`) | Dados (`dados.db`, `monitor.log`) |
|---|---|---|
| Windows | `%APPDATA%\MonitorInternet` | `%LOCALAPPDATA%\MonitorInternet` |
| Linux | `~/.config/monitor-internet` | `~/.local/share/monitor-internet` |

A variável `NETMONITOR_HOME` redireciona tudo para uma única pasta (usada nos testes).
`monitor.log` é o registro de erros do app (rotativo, 1 MB), diferente do log técnico dos testes.

### 6.2 Tabelas

| Tabela | Conteúdo | Retenção |
|---|---|---|
| `samples` | uma linha por ciclo de ping, com o detalhe por alvo | `raw_retention_days` |
| `minutes` | resumo por minuto da conexão | permanente |
| `outages` | início, fim e causa das quedas | permanente |
| `wifi_samples` | leituras do Wi-Fi | `raw_retention_days` |
| `wifi_minutes` | resumo por minuto do Wi-Fi | permanente |
| `wifi_events` | conexões, desconexões e trocas | permanente |
| `speedtests` | resultados e passos de cada teste | permanente |
| `logs` | registros técnicos do sistema | `raw_retention_days` |

Detalhe por alvo em `samples.detail`: `ip=latência` ou `ip!código`, separados por espaço; o
prefixo `*` marca o roteador. Exemplo: `1.1.1.1=5.0 8.8.8.8!11010 *192.168.0.1=2.9`.

Bancos de versões anteriores recebem as colunas novas automaticamente. Quedas deixadas abertas por
um encerramento inesperado são fechadas na próxima abertura. Como o log depende de `samples`, ele
só detalha pings dentro do prazo de retenção.

## 7. Build, execução e testes

```bash
uv sync
uv run python -m netmonitor       # opções: --minimized, --theme light|dark
uv run pytest
```

- Windows: `packaging\build_windows.ps1`, que gera `dist\MonitorInternet\MonitorInternet.exe`.
- Linux: `bash packaging/build_linux.sh` (`--install` cria o atalho no menu).
- `tests/ui_snapshot.py` gera capturas com dados fictícios; `tests/make_demo.py` gera um Excel e um
  PDF de exemplo; `tests/linux_check.py` verifica recursos específicos do Linux.

## 8. Limitações e pendências

- Somente IPv4.
- O build para Linux ainda não foi validado em uma máquina Linux real; o Wi-Fi no Linux não foi
  testado em hardware (o WSL não tem Wi-Fi).
- Intervalos abaixo de 1 s podem ser limitados por servidores públicos, o que aparece como perda.
- No Windows 11, ler o Wi-Fi exige os Serviços de localização ligados.
- No GNOME, o ícone na bandeja exige a extensão AppIndicator.
- Não há teste de uso prolongado (dias seguidos) documentado.
- Os pings sobem durante o teste de velocidade.
