# DucksDrive — Cliente de Nuvem e Interface Gráfica Rclone para Linux

<p align="center">
  <img width="237" height="42" alt="DucksDrive Logo" src="https://github.com/user-attachments/assets/6aa5909b-98e9-4117-a825-7c1d09ec7ce2" />
</p>

<p align="center">
  <a href="https://patopatetico2-lab.github.io/ducksdrive/"><img src="https://img.shields.io/badge/Site%20Oficial-PT--BR-0078d4?style=flat&logo=googlechrome&logoColor=white" alt="Site Oficial PT-BR" /></a>
  <a href="https://patopatetico2-lab.github.io/ducksdrive/en/"><img src="https://img.shields.io/badge/Website-English-0078d4?style=flat&logo=googlechrome&logoColor=white" alt="Official Website English" /></a>
  <a href="https://github.com/Patopatetico2-lab/ducksdrive/releases"><img src="https://img.shields.io/github/v/release/Patopatetico2-lab/ducksdrive?color=2ea44f&label=Releases&logo=github" alt="GitHub Releases" /></a>
  <a href="https://github.com/Patopatetico2-lab/ducksdrive/actions/workflows/ci.yml"><img src="https://github.com/Patopatetico2-lab/ducksdrive/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
  <a href="https://github.com/Patopatetico2-lab/ducksdrive/actions/workflows/ci.yml"><img src="https://img.shields.io/badge/tests-107%20passed-brightgreen?logo=pytest&logoColor=white" alt="Tests Status" /></a>
  <a href="https://github.com/astral-sh/ruff"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json" alt="Code style: ruff" /></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.10%2B-blue?style=flat&logo=python&logoColor=white" alt="Python 3.10+" /></a>
  <a href="https://pypi.org/project/PySide6/"><img src="https://img.shields.io/badge/GUI-PySide6%20%2F%20Qt6-41cd52?style=flat&logo=qt&logoColor=white" alt="PySide6 / Qt6" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/Licen%C3%A7a-MIT-yellow.svg" alt="MIT License" /></a>
</p>

> 🌐 **Site Oficial (PT-BR):** [https://patopatetico2-lab.github.io/ducksdrive/](https://patopatetico2-lab.github.io/ducksdrive/)  
> 🌍 **Official Website (English):** [https://patopatetico2-lab.github.io/ducksdrive/en/](https://patopatetico2-lab.github.io/ducksdrive/en/)  
> 📦 **Downloads e Pacotes Prontos (AppImage, Flatpak, .deb, Pacman):** [GitHub Releases](https://github.com/Patopatetico2-lab/ducksdrive/releases)

Interface gráfica em Python (PySide6/Qt6) para montar e gerenciar nuvens e unidades de rede pelo `rclone` e `FUSE3` no Linux. A experiência do cliente do Google Drive do Windows e do RaiDrive no Linux: ícone na bandeja do sistema, painel flutuante com telemetria em tempo real, controle de cache VFS e a nuvem integrada diretamente como uma pasta nativa no seu gerenciador de arquivos favorito.

> **In English — Free, Open-Source Qt6 Rclone GUI & FUSE3 Cloud Drive Mounter for Linux:**  
> DucksDrive mounts Google Drive, OneDrive, Dropbox, Proton Drive, Backblaze B2, S3/R2/Wasabi/MinIO, Nextcloud/WebDAV, SMB/NAS, Mega, SFTP, and `rclone crypt` vaults on demand via `FUSE3` (Python 3.10+, PySide6/Qt6, bundled `rclone v1.76.1` in AppImage/Flatpak) — an MIT-licensed alternative to Insync, RaiDrive, and Rclone Browser.  
> Works on Wayland & X11 (KDE Plasma, GNOME Window Mode without extensions, XFCE, Cinnamon) with Multi-Mount via Unix sockets, a live `QPainter` tray panel, asymmetric bandwidth caps, custom Google Drive OAuth Client ID (April 2027-ready), and Dolphin/Nautilus/Nemo shortcuts.  
> [English Website](https://patopatetico2-lab.github.io/ducksdrive/en/) · [Insync & Rclone Browser Comparison](https://patopatetico2-lab.github.io/ducksdrive/en/insync-alternative-linux/) · [English Summary below](#english-summary)

Compatível com KDE Plasma, GNOME, XFCE, Cinnamon e outros ambientes de desktop Linux.

---

### Conteúdo
- [O que ele faz](#o-que-ele-faz)
- [Novidades da Versão 1.1.5](#novidades-da-versão-115)
- [Como configurar uma nuvem](#como-configurar-uma-nuvem)
- [Configurações](#configurações)
- [Arquitetura e Módulos do Projeto](#arquitetura-e-módulos-do-projeto)
- [Requisitos](#requisitos)
- [Instalação](#instalação)
- [Desinstalação](#desinstalação)
- [Solução de problemas](#solução-de-problemas)
- [Como Contribuir](#como-contribuir)
- [English Summary](#english-summary)

---

<img width="780" alt="Demonstração do DucksDrive" src="docs/assets/demo.gif" />

## O que ele faz

Clicando no ícone da bandeja, abre um painel flutuante com o uso de espaço da nuvem (quota), um botão para pausar ou retomar os envios na hora e a lista de transferências ativas: barra de progresso por arquivo, velocidade em MB/s, tempo restante (HH:MM:SS) e um gráfico com o histórico de velocidade de transferência, desenhado com `QPainter`.

A nuvem é montada via FUSE em `~/CloudDrives/{nome_do_remoto}` (ou em qualquer pasta customizada). Depois de pedir a montagem, o app confere por até 30 segundos se ela realmente aconteceu, sem travar. Um `QTimer` fica de olho no processo do FUSE em segundo plano, e se ele cair do nada o estado do app é atualizado. Ao fechar, o app espera até 15 segundos para o cache terminar de ser gravado na nuvem.

Na barra lateral do Dolphin (KDE) e dos gerenciadores GTK (Nautilus, Thunar, Nemo) ele cria um atalho com o nome do remoto. No KDE, antes de mexer no arquivo de favoritos, o app salva uma cópia em `user-places.xbel.bak`.

Quando não tem nada sendo transferido, o painel mostra os **arquivos enviados recentemente**. Se o drive estiver desconectado, o mesmo botão de pausar vira **Conectar / Reconectar**. O painel pode ser arrastado para qualquer lugar da tela (funciona no Wayland e no X11).

Antes de desconectar, trocar de nuvem ou sair, o app verifica se ainda tem arquivo na fila de envio do cache VFS. Se tiver, ele avisa e oferece a opção **Aguardar e sair**, que só fecha depois que tudo subiu.

No submenu de cada nuvem também dá para:
- **Montar (Somente Leitura)**, para não correr o risco de apagar ou alterar nada sem querer;
- **Testar Conexão**, que diz se a nuvem está respondendo e, se o token OAuth tiver expirado, oferece **reautorizar pelo navegador** na hora;
- **Configurações da Nuvem...**, para personalizar ponto de montagem, bucket/subpasta remota, limites de banda e flags exclusivas do Rclone;
- **Remover** a nuvem (o `rclone.conf` ganha um backup `.bak` antes).

E no menu principal tem **Atualizar Pastas**, que recarrega a listagem da nuvem (`vfs/refresh`) sem precisar desmontar.

Os logs ficam em `~/.local/share/ducksdrive/ducksdrive.log`, com rotação automática de até 5 MB (`RotatingFileHandler`). Cada montagem também gera um log do rclone (`rclone-{remoto}-{data}.log`) na mesma pasta, mantendo os 5 mais recentes por remoto.

<img width="360" alt="Painel em transferência" src="docs/assets/status-popup-active.png" /> <img width="360" alt="Painel conectado" src="docs/assets/status-popup-idle.png" />

---

## Novidades da Versão 1.1.5

A versão **1.1.5** (junto ao trabalho recente em `main`) consolida 3 modos de autenticação no Google Drive, `rclone v1.76.1` embutido, menus de contexto nativos sincronizados com o idioma do app, integração real com Flatpak, diagnóstico de ambiente e alertas proativos de saúde:

- **Google Drive com 3 Modos de Login + Rclone `v1.76.1` embutido**: escolha entre **OAuth pelo navegador** (padrão ou `Client ID`/`Client Secret` próprio), **Token OAuth manual** (`rclone authorize "drive"`) e **Conta de Serviço JSON** (*Service Account*, com validação e rollback automático em erro/cancelamento). AppImage e Flatpak agora trazem o `rclone v1.76.1`.
- **Menus de Contexto Nativos (Dolphin, Nautilus e Nemo) + Integração Flatpak**: gere e copie links compartilháveis (`rclone link`), **copie o caminho na nuvem** (`remoto:caminho`) e abra no navegador direto pelo botão direito. Os menus atualizam o idioma ao vivo sem reiniciar, usam `X-KDE-Protocols=file` no Dolphin, podem ser ligados/desligados em **Configurações → Geral**, e no Flatpak gravam em `~/.local/share` do host com fallback de clipboard via `flatpak-spawn --host` (`wl-copy`/`xclip`/`xsel`).
- **Card "Ambiente do Sistema" e Diagnóstico `.zip` Sanitizado**: em **Configurações → Segurança e Manutenção**, confira rapidamente `rclone`, `FUSE3 (fusermount3)`, área de transferência (`wl-copy`/`xclip`), `secret-tool` e notificações, com comando pronto por distro (`pacman`, `dnf`, `zypper`, `apt`) e botões **Copiar Comando** / **Reverificar**.
- **Alertas de Saúde OAuth e Cache VFS**: aviso visual a partir de `85%` do limite de cache no SSD e banner clicável em `>= 90%` ou quando um token OAuth estiver inválido/expirando sem `refresh_token`, levando direto às Configurações correspondentes.
- **Notas da Release dentro do App + Fallback Anti-Rate-Limit (`main`)**: diálogo interno exibindo as novidades em Markdown/HTML antes de abrir o navegador e fallback automático via `/releases/latest` + `/releases.atom` caso a API REST do GitHub retorne `HTTP 403` (limite de 60 req/h por IP).
- **Auto-Detecção de Idioma, Multi-Mount via Unix Sockets, Cofres `rclone crypt` e Sleep/Wake**: detecção automática de `pt_BR` / `en_US` pelo locale do sistema no primeiro boot, sockets Unix dedicados por montagem (`/run/user/$UID/ducksdrive/rc-<remoto>.sock`), montagem de bucket/subpasta (`remote_path`), criptografia/descriptografia do `rclone.conf` na GUI e reconexão pós-suspensão (`QtDBus`).

```
               ┌────────────────────────────────────────────────────────┐
               │                 DucksDrive GUI / Tray                  │
               │   (Status Popup • Multi-Mount Selector • Log Viewer)   │
               └───────────────┬────────────────────────┬───────────────┘
                               │                        │
               ┌───────────────▼────────┐      ┌────────▼──────────────┐
               │    RcloneDaemon #1     │      │    RcloneDaemon #2    │
               │Drive (rc-gdrive.sock)  │      │OneDrive(rc-onedr.sock)│
               └───────────────┬────────┘      └────────┬──────────────┘
                               │                        │
                 FUSE: ~/CloudDrives/gdrive     FUSE: ~/CloudDrives/onedrive
```

### 1. 🚀 Montagem Simultânea (Multi-Mount)
- **Conecte múltiplas nuvens simultaneamente**: acesse seu Google Drive de trabalho, seu OneDrive pessoal e seu servidor S3 ou Nextcloud ao mesmo tempo.
- **Isolamento de daemons e Unix Domain Sockets**: cada nuvem conectada roda em um processo `rclone mount` independente, com credenciais aleatórias em memória e socket Unix dedicado (`/run/user/$UID/ducksdrive/rc-<remoto>.sock`, com fallback para porta TCP dinâmica livre de colisões).
- **Seletor rápido no painel flutuante**: dropdown no topo do painel para alternar instantaneamente as estatísticas, quota e gráfico de velocidade entre as nuvens ativas.
- **Ações individuais e Desconexão Geral Segura**: a bandeja oferece controle individual de montagem/desmontagem por nuvem e a opção **"Desconectar Todas as Nuvens"**, que inspeciona a fila VFS de cada daemon ativo para garantir que nenhum upload seja interrompido.

### 2. 📋 Visualizador de Logs Integrado (Log Viewer)
- **Janela diagnóstica em tempo real**: acesse os logs diretamente em **Configurações... → Ver Logs de Diagnóstico**.
- **Filtro de severidade e busca ao vivo**: filtre por `Todos`, `Avisos e Erros (WARN + ERR)` ou `Somente Erros (ERROR)`, com barra de pesquisa instantânea e auto-scroll inteligente.
- **Alternância entre fontes de log**: selecione entre o log geral do aplicativo (`ducksdrive.log`) ou os logs individuais gerados por cada remoto montado (`rclone-{remoto}-{timestamp}.log`).
- **Exportação rápida e diagnóstico sanitizado**: copie o conteúdo para a área de transferência ou exporte um pacote **Diagnóstico (`.zip`)** sanitizado em 1 clique para facilitar relatos de bugs.

### 3. ⚙️ Configurações por Remoto (Per-Remote Settings)
- **Diálogo exclusivo por unidade de nuvem**: acessível via **Gerenciar Nuvens → [Sua Nuvem] → Configurações da Nuvem...**.
- **Ponto de montagem e Bucket / Subpasta Remota (`remote_path`)**: monte em diretórios customizados (ex.: `/mnt/dados/backup`, `~/Projetos/drive`) ou direto em um bucket/subdiretório específico (essencial para chaves restritas no S3/R2/B2, SMB e SFTP).
- **Perfil, cache VFS e banda dedicados**: escolha perfil de desempenho, limite de cache no SSD, banda simétrica/assimétrica (ex.: `4M:off`) e modo somente leitura por nuvem, sobrescrevendo os padrões globais.
- **Client ID próprio do Google Drive e flags extras**: informe `Client ID` / `Client Secret` próprios do Google Cloud (com aviso automático para reautorizar o token) e argumentos adicionais como `--drive-shared-with-me` ou `--fast-list`.

### 4. 🔔 Notificações Nativas do Desktop
- **Despacho assíncrono via D-Bus**: integração nativa com o subsistema de notificações do Linux (`org.freedesktop.Notifications`) e `notify-send`.
- **Fallback resiliente**: se os serviços D-Bus não responderem, as mensagens são automaticamente encaminhadas via `QSystemTrayIcon.showMessage`.
- **Eventos informativos**: alertas nativos ao concluir lotes de sincronização em segundo plano, conectar/desconectar unidades com sucesso ou registrar falhas de rede.

### 5. 🪟 Suporte a GNOME Vanilla / Modo Janela Fallback
- **Inicialização sem travamento**: elimina o atraso de 30 segundos ao iniciar em distribuições GNOME puro (Fedora Workstation, Debian GNOME) onde extensões de bandeja (AppIndicator) não estão ativas.
- **Modo Janela / Dashboard**: quando nenhuma bandeja do sistema for detectada, o DucksDrive inicia automaticamente como janela padrão com todas as opções de gerenciamento, acompanhado de orientações instrutivas sobre como ativar a extensão AppIndicator caso prefira o ícone de bandeja.

### 6. 🔄 Verificador de Atualizações Integrado (Update Checker)
- **Checagem assíncrona com fallback anti-rate-limit (`main`)**: consulta periódica em segundo plano na API do GitHub Releases (cache de 24h) com fallback automático para `/releases/latest` + feed `/releases.atom` caso a API REST retorne `HTTP 403`/`429`/`5xx`.
- **Botão de verificação manual**: botão **Verificar Atualizações** disponível no diálogo de Configurações para checagem sob demanda.
- **Notas da release dentro do app**: exibe o resumo das novidades (Markdown/HTML) em diálogo próprio antes de abrir a página de download (`AppImage`, `.deb`, `.pkg.tar.zst`, `.flatpak`).

---

## Como configurar uma nuvem

Quando ainda não há nuvens configuradas, o painel flutuante exibe diretamente o botão **`+ Adicionar Nuvem`**. Também é possível acessar pelo menu do ícone na bandeja em **Gerenciar Nuvens → Adicionar Nova Nuvem...**. Dá para adicionar serviços com login via navegador (Google Drive, OneDrive, Dropbox, Box e pCloud), **Proton Drive**, **Backblaze B2**, **SMB / Samba (NAS local)**, servidores com credenciais diretas e presets prontos (**Amazon S3, Cloudflare R2, Wasabi, MinIO**, Nextcloud / WebDAV, Mega, FTP, SFTP) e **Cofres Criptografados (`rclone crypt`)** sobre qualquer nuvem existente.

> **Google Drive (3 modos de login e aviso 2027):** você pode conectar via **OAuth pelo navegador** (padrão ou com seu próprio `Client ID` e `Client Secret`), **Token OAuth manual** (`rclone authorize "drive"`) ou **Conta de Serviço JSON**. Com a mudança de cotas *Standard/Scaled* da Drive API em **1º de abril de 2027**, recomenda-se preparar seu próprio `Client ID` no Google Cloud e publicar o app como **In production** (no modo *Testing*, os tokens expiram a cada **7 dias**).

Depois de criada, é só escolher a nuvem no menu para montar.

<img width="400" alt="Nova nuvem OAuth" src="docs/assets/new-remote-oauth.png" /> <img width="400" alt="Nova nuvem S3" src="docs/assets/new-remote-s3.png" />

## Configurações

Ficam em `~/.config/ducksdrive/config.json` e dá para mexer pela tela de configurações do app (3 abas: *Geral*, *Desempenho e Cache* e *Segurança e Manutenção*):

- **Perfil de Desempenho**: presets *Equilibrado (Uso diário rápido)*, *Vídeos e Arquivos Grandes (Streaming suave)* e *Envio Suave (Não deixa a internet lenta)*.
- `--bwlimit`: limite de banda simétrico (`10M`) ou assimétrico (`4M:off` para limitar upload sem travar download), ou `off` para sem limite, aplicado em tempo real via API RC sem precisar desmontar.
- `--vfs-cache-mode`, `--vfs-cache-max-size` e `--vfs-cache-max-age`: modo do cache (`full`, `writes`, `minimal` ou `off`), limite no SSD (ex: `10G`), retenção configurável (`1h` a `7 dias`), alerta visual quando perto do limite e botão **Limpar Cache Agora**.
- `--transfers`: quantos arquivos são sincronizados ao mesmo tempo, tipo `4`.
- **Idioma e Tema**: Português (Brasil) ou Inglês (EUA) com auto-detecção pelo locale do sistema no primeiro boot e troca ao vivo (inclusive nos menus de contexto); tema Automático, Escuro (`#202326`) ou Claro (`#ffffff`).
- **Integração com gerenciador de arquivos (`context_menu_integration`)**: liga ou desliga as ações de botão direito no Dolphin, Nautilus e Nemo.
- **Chaveiro do Sistema e `rclone.conf` criptografado**: protege senhas das nuvens com `secret-tool` e permite validar, criptografar ou descriptografar o `rclone.conf` direto pela GUI.
- **Reconexão automática (`auto_reconnect` / `last_remote`) e Autostart**: lembra as nuvens ativas, remonta ao iniciar e reconecta após suspensão (`Sleep/Wake`).
- **Ambiente do Sistema e Atualizações**: card de diagnóstico de dependências (`rclone`, `FUSE3`, clipboard, `secret-tool`, notificações) com comando de instalação por distro e botão **Verificar Atualizações** exibindo as notas da release no app.

<img width="540" alt="Tela de configurações" src="docs/assets/settings-dialog.png" />

## Arquitetura e Módulos do Projeto

O DucksDrive é organizado no pacote Python [`ducksdrive/`](ducksdrive) (PySide6 / Qt6), dividindo responsabilidades entre núcleo (`core`), sistema (`system`) e interface (`ui`):

| Módulo / Arquivo | Responsabilidade Técnica |
|---|---|
| [`ducksdrive/main.py`](ducksdrive/main.py) | **Ponto de Entrada e Ciclo de Vida**: trava de instância única com `QLockFile` + IPC via Unix socket para focar a janela existente, detecção de idioma no primeiro boot, fallback para Modo Janela no GNOME, sincronização de autostart/menus de contexto, verificação mínima do Rclone (`>= 1.63.0`) e captura de sinais (`SIGINT`/`SIGTERM`). |
| [`ducksdrive/core/rclone_daemon.py`](ducksdrive/core/rclone_daemon.py) | **Daemon de Montagem FUSE e Ciclo de Vida do Drive Virtual**: gerencia subprocessos concorrentes de montagem via `rclone mount`, isola a API RC via Unix Domain Sockets (com fallback TCP dinâmico), gera credenciais aleatórias em memória, orquestra flags VFS e executa desmontagem segura com fallback dinâmico para `fusermount3` ou `fusermount`. |
| [`ducksdrive/ui/gui_tray.py`](ducksdrive/ui/gui_tray.py) | **Interface da Bandeja (System Tray)**: ícone da área de notificação (`QSystemTrayIcon`), menus contextuais dinâmicos da bandeja e do painel, suporte a Multi-Mount, retradução ao vivo (incluindo menus de contexto), checagem de uploads pendentes e fluxos de autenticação OAuth. |
| [`ducksdrive/ui/status_popup.py`](ducksdrive/ui/status_popup.py) | **Painel Flutuante de Telemetria**: janela frameless (`Qt.Tool`) compatível com Wayland e X11, onboarding `+ Adicionar Nuvem`, seletor de nuvem ativa, alertas de saúde OAuth e cache VFS próximo do limite, botão pausar/retomar e controles rápidos de banda/VFS. |
| [`ducksdrive/ui/popup_widgets.py`](ducksdrive/ui/popup_widgets.py) | **Widgets de Telemetria, Quota e Release Notes**: gráfico histórico de velocidade com `QPainter`, itens individuais de transferência/histórico recente, worker assíncrono de quota (`QuotaWorkerThread`) e diálogo interno de notas da release (`show_release_notes_dialog`). |
| [`ducksdrive/ui/new_remote_dialog.py`](ducksdrive/ui/new_remote_dialog.py) | **Assistente de Nova Nuvem**: diálogo dinâmico com 3 modos de login no Google Drive (OAuth navegador/Client ID próprio, token manual e Service Account JSON), presets S3, `remote_path`, `rclone crypt` e credenciais diretas (WebDAV, Mega, SMB, B2, FTP/SFTP). |
| [`ducksdrive/ui/turbo_transfer_dialog.py`](ducksdrive/ui/turbo_transfer_dialog.py) | **Transferência Turbo Paralela**: diálogo e worker dedicados (`rclone copy` multi-stream) para lotes de arquivos fora do gargalo sequencial do FUSE. |
| [`ducksdrive/ui/log_viewer.py`](ducksdrive/ui/log_viewer.py) | **Visualizador de Logs Integrado**: janela diagnóstica em tempo real para `ducksdrive.log` e logs individuais de cada remoto, filtros por severidade (`ALL`, `WARN+ERR`, `ERROR`), busca textual ao vivo, cópia rápida e exportação de pacote `.zip` sanitizado. |
| [`ducksdrive/ui/remote_settings_dialog.py`](ducksdrive/ui/remote_settings_dialog.py) | **Configurações por Remoto**: personalização individual por drive (ponto de montagem, `remote_path`, perfil/cache, banda assimétrica, Client ID do Google Drive, modo somente leitura e flags extras). |
| [`ducksdrive/ui/settings_dialog.py`](ducksdrive/ui/settings_dialog.py) | **Janela de Configurações Globais**: 3 abas (*Geral*, *Desempenho e Cache*, *Segurança e Manutenção*) com toggle de menu de contexto, limites de banda, cache VFS, criptografia do `rclone.conf`, card **Ambiente do Sistema**, checagem de atualizações e desinstalação segura. |
| [`ducksdrive/system/notifications.py`](ducksdrive/system/notifications.py) | **Notificações Nativas do Desktop**: despacho assíncrono via D-Bus (`org.freedesktop.Notifications`) e `notify-send` com fallback para `QSystemTrayIcon` para avisos de conclusão de uploads, conexões e erros. |
| [`ducksdrive/system/power_monitor.py`](ducksdrive/system/power_monitor.py) | **Monitor de Energia (Sleep/Wake)**: escuta `PrepareForSleep` do `systemd-logind` via D-Bus (`QtDBus`) para tirar snapshot das nuvens ativas antes da suspensão e reconectar automaticamente ao acordar. |
| [`ducksdrive/system/updater.py`](ducksdrive/system/updater.py) | **Verificador de Atualizações**: checagem assíncrona na API do GitHub Releases (cache de 24h) com fallback automático para `/releases/latest` + `/releases.atom` em `HTTP 403`/`429`/`5xx`, e parsing semver. |
| [`ducksdrive/core/rclone_stats.py`](ducksdrive/core/rclone_stats.py) | **Coleta de Estatísticas RC**: polling periódico dos endpoints `/core/stats` e `/core/transferred` da API RC, calculando taxas de transferência (MB/s), ETA e histórico recente de uploads. |
| [`ducksdrive/core/rclone_config.py`](ducksdrive/core/rclone_config.py) | **Gerenciador de Configuração do Rclone**: leitura direta do `rclone.conf`, criação assíncrona de remotos, verificação rápida de saúde OAuth, teste de conectividade (`rclone about`), geração de links públicos e reconexão automática. |
| [`ducksdrive/core/rclone_settings.py`](ducksdrive/core/rclone_settings.py) | **Persistência de Preferências**: carregamento/gravação atômica em `~/.config/ducksdrive/config.json`, resolução de idioma inicial, parser de tamanhos (`parse_size_to_bytes`), detecção de tema do sistema e ciclo de portas RC. |
| [`ducksdrive/system/filemanager_integration.py`](ducksdrive/system/filemanager_integration.py) | **Integração com Gerenciadores de Arquivos e Diagnóstico**: atalhos laterais (Dolphin `user-places.xbel` com `.bak` + GTK), menus de contexto (Dolphin, Nautilus e Nemo com *Copiar Link*, *Copiar Caminho na Nuvem* e *Abrir na Web*), caminhos/clipboard do host no Flatpak (`flatpak-spawn --host`) e diagnóstico de dependências CLI. |
| [`ducksdrive/system/keyring_manager.py`](ducksdrive/system/keyring_manager.py) | **Integração com Chaveiro do Sistema**: armazenamento e recuperação segura da senha de criptografia do `rclone.conf` via Secret Service / `secret-tool`, além de validação e criptografia/descriptografia pela GUI. |
| [`ducksdrive/system/vfs_inhibitor.py`](ducksdrive/system/vfs_inhibitor.py) | **Inibidor de Desligamento VFS**: bloqueio temporário via `systemd-inhibit` enquanto há uploads pendentes na fila de gravação VFS. |
| [`ducksdrive/i18n.py`](ducksdrive/i18n.py) | **Internacionalização**: dicionário e função `tr()` para alternância instantânea entre Português (Brasil) e Inglês (EUA) com auto-detecção de locale do sistema (`detect_system_language`). |
| [`ducksdrive/resources.py`](ducksdrive/resources.py) | **Resolução de Recursos**: localização centralizada de pacotes e ícones (`ducksdrive/assets/icon.svg`) em desenvolvimento, AppImage, Flatpak e pacotes do sistema. |

## Requisitos

- Linux com **FUSE3** (`fuse3`)
- **rclone 1.63 ou mais novo** (o AppImage e o Flatpak já trazem o rclone embutido)
- Para os pacotes nativos e o script: **Python 3.10+** e **PySide6 6.6+**

## Instalação

### Arch Linux / CachyOS / Manjaro (Nativo via Pacman)
Instalação direta em 1 comando via Pacman:
```bash
curl -Lo /tmp/ducksdrive-1.1.5-1-any.pkg.tar.zst https://github.com/Patopatetico2-lab/ducksdrive/releases/download/v1.1.5/ducksdrive-1.1.5-1-any.pkg.tar.zst && sudo pacman -U /tmp/ducksdrive-1.1.5-1-any.pkg.tar.zst && rm -f /tmp/ducksdrive-1.1.5-1-any.pkg.tar.zst
```
Ou compilando direto do repositório com `makepkg`:
```bash
git clone https://github.com/Patopatetico2-lab/ducksdrive.git && cd ducksdrive && makepkg -si
```

### Debian / Ubuntu / Linux Mint / Zorin OS (Nativo via .deb)
Instalação direta em 1 comando via `apt`:
```bash
curl -Lo /tmp/ducksdrive_1.1.5-1_all.deb https://github.com/Patopatetico2-lab/ducksdrive/releases/download/v1.1.5/ducksdrive_1.1.5-1_all.deb && sudo apt install -y /tmp/ducksdrive_1.1.5-1_all.deb && rm -f /tmp/ducksdrive_1.1.5-1_all.deb
```

### Pelo script (instala no sistema)
```bash
git clone https://github.com/Patopatetico2-lab/ducksdrive.git
cd ducksdrive
chmod +x install.sh
./install.sh
```
O script detecta se a distro usa `apt` (Debian/Ubuntu), `pacman` (Arch), `dnf` (Fedora/RHEL) ou `zypper` (openSUSE), instala o `rclone` e o `fuse3`, cria um venv, instala o PySide6 e registra o atalho e o ícone do app.

### Pelo Flatpak
Baixe o `ducksdrive.flatpak` da aba de [Releases](https://github.com/Patopatetico2-lab/ducksdrive/releases) e instale (o **`rclone v1.76.1`** já vem junto; o runtime `org.kde.Platform 6.11` é baixado do Flathub automaticamente):
```bash
curl -Lo /tmp/ducksdrive.flatpak https://github.com/Patopatetico2-lab/ducksdrive/releases/download/v1.1.5/ducksdrive.flatpak && flatpak install --user -y /tmp/ducksdrive.flatpak && rm -f /tmp/ducksdrive.flatpak
```
> Para montar via FUSE e criar os atalhos no gerenciador de arquivos, o Flatpak precisa de acesso amplo ao sistema (`--filesystem=host` e `--device=all`).

### Pelo AppImage (portátil)
Baixe o `.AppImage` direto na aba de [Releases](https://github.com/Patopatetico2-lab/ducksdrive/releases) (ele já traz o **`rclone v1.76.1`** embutido), dê permissão de execução e rode:
```bash
curl -Lo DucksDrive-x86_64.AppImage https://github.com/Patopatetico2-lab/ducksdrive/releases/latest/download/DucksDrive-x86_64.AppImage
chmod +x DucksDrive-x86_64.AppImage
./DucksDrive-x86_64.AppImage
```
Ou gere um localmente rodando `./packaging/build_appimage.sh`.

## Desinstalação

O botão **Desinstalar** na tela de configurações do app desmonta as nuvens, limpa os atalhos e apaga as configurações. Ele pergunta antes se você quer apagar também as nuvens do rclone. Depois disso, remova o pacote de acordo com o jeito que você instalou:

| Instalado via | Como remover |
|---|---|
| pacman / makepkg | `sudo pacman -R ducksdrive` |
| .deb | `sudo apt remove ducksdrive` |
| Flatpak | `flatpak uninstall --delete-data io.github.patopatetico2_lab.ducksdrive` |
| Script `install.sh` | `./uninstall.sh` na pasta do projeto |
| AppImage | o próprio botão **Desinstalar** já apaga o arquivo `.AppImage` |

## Solução de problemas

- **Logs e Diagnóstico `.zip`:** Acesse em **Configurações... → Ver Logs de Diagnóstico** (com botão para exportar pacote `.zip` sanitizado) ou inspecione diretamente `~/.local/share/ducksdrive/ducksdrive.log` (app) e `~/.local/share/ducksdrive/rclone-*.log` (rclone). Anexe o pacote ao abrir uma [issue](https://github.com/Patopatetico2-lab/ducksdrive/issues).
- **Copiar link / dependência opcional ausente (`wl-clipboard`, `xclip`, `libsecret`):** abra **Configurações → Segurança e Manutenção → Ambiente do Sistema** para ver o que está faltando e copiar o comando de instalação exato da sua distro.
- **Pasta travada / "Transport endpoint is not connected":** feche o app e rode `fusermount3 -uz ~/CloudDrives/NOME_DA_NUVEM`.
- **Nuvem parou de conectar do nada ou token Google Drive expira toda semana:** use **Gerenciar Nuvens → (sua nuvem) → Testar Conexão** para reautorizar pelo navegador. Se usar Client ID próprio do Google Cloud, publique o app em **In production** (em *Testing* o token expira a cada 7 dias).
- **Ambiente GNOME sem ícone na bandeja:** se você utiliza GNOME puro no Fedora, Debian ou Ubuntu sem bandeja, instale a extensão [AppIndicator and KStatusNotifierItem Support](https://extensions.gnome.org/extension/615/appindicator-support/). O DucksDrive funcionará perfeitamente em Modo Janela enquanto a extensão não estiver presente.

## Como Contribuir

Adoramos receber contribuições da comunidade! Para instruções detalhadas sobre como configurar o ambiente de desenvolvimento local, rodar a suíte de testes com `pytest`, validar a formatação com `ruff` e enviar Pull Requests, consulte nosso **[Guia de Contribuição (CONTRIBUTING.md)](CONTRIBUTING.md)**.

Relatos de vulnerabilidades de segurança devem seguir as orientações em **[SECURITY.md](SECURITY.md)**.

---

<details>
<summary>English summary</summary>

### About
**DucksDrive** is a free, open-source Python (PySide6/Qt6) desktop client and GUI for mounting and managing cloud drives via `rclone` and `FUSE3` on Linux — bringing the Windows Google Drive for Desktop and RaiDrive experience to Linux. Works on KDE Plasma, GNOME, XFCE, Cinnamon, and other desktop environments.

- 🌐 **Official Website (English):** [https://patopatetico2-lab.github.io/ducksdrive/en/](https://patopatetico2-lab.github.io/ducksdrive/en/) ([Português](https://patopatetico2-lab.github.io/ducksdrive/))
- 📦 **Download Releases:** [GitHub Releases](https://github.com/Patopatetico2-lab/ducksdrive/releases)

Designed as a modern, lightweight alternative to **Insync**, **RaiDrive**, **Rclone Browser**, and **RcloneTray** on Linux.

### Key Features (v1.1.5)
- **3 Google Drive Login Modes & Bundled `rclone v1.76.1`**: Browser OAuth (shared or custom `Client ID` / `Client Secret`), manual OAuth token (`rclone authorize "drive"`), and Service Account JSON with automatic rollback on cancel/error; AppImage and Flatpak bundle `rclone v1.76.1`.
- **Native File Manager Context Menus & Flatpak Host Support**: Right-click actions in **Dolphin**, **Nautilus**, and **Nemo** to *Copy Shareable Link*, *Copy Cloud Path* (`remote:path`), and *Open on Web*, with live language sync, `X-KDE-Protocols=file` for Dolphin, a Settings toggle, Flatpak host `~/.local/share` menu installation, and `flatpak-spawn --host` clipboard fallback (`wl-copy`/`xclip`/`xsel`).
- **System Environment Diagnostics & Sanitized `.zip` Logs**: Card under **Settings → Security & Maintenance** checking `rclone`, `FUSE3`, clipboard, `secret-tool`, and notifications with a distro-specific install command (`pacman`/`dnf`/`zypper`/`apt`), plus live log viewer and sanitized `.zip` diagnostic bundle export.
- **Proactive OAuth & VFS Cache Health Alerts**: Amber/red cache indicator at `>= 85%` of the configured SSD limit and clickable health banners for `>= 90%` cache usage or expiring/invalid OAuth tokens without a `refresh_token`.
- **In-App Release Notes & Zero-Quota GitHub Fallback (`main`)**: Displays Markdown/HTML release notes before opening the download page, and falls back to `/releases/latest` + `/releases.atom` when `api.github.com` returns `HTTP 403`/`429`/`5xx`.
- **Simultaneous Multi-Mount & Sleep/Wake Resilience**: Isolated `RcloneDaemon` processes over per-remote Unix Domain Sockets (with dynamic TCP fallback), `remote_path` bucket/subfolder mounting, `systemd-inhibit` upload safety, and automatic post-suspend reconnection via `QtDBus`.
- **Encrypted Vaults (`rclone crypt`) & GUI `rclone.conf` Encryption**: Built-in wizard for `crypt`, `Proton Drive`, `Backblaze B2`, `SMB/Samba`, S3 presets, and Secret Service / `secret-tool` backed encryption/decryption of `rclone.conf`.
- **GNOME Window Mode, Onboarding & First-Boot Locale**: Instant tray-less fallback on vanilla GNOME, single-instance IPC window focus, direct `+ Add Cloud` onboarding button, and automatic `pt_BR` / `en_US` locale detection on first run.

### Architecture & Project Structure
- [`ducksdrive/main.py`](ducksdrive/main.py): Application entrypoint, single-instance lock (`QLockFile`) with IPC focus, first-boot locale detection, tray detection & GNOME window mode fallback, signal handling (`SIGINT`/`SIGTERM`).
- [`ducksdrive/core/rclone_daemon.py`](ducksdrive/core/rclone_daemon.py): Multi-daemon FUSE manager, Unix Domain Socket RC isolation (dynamic TCP fallback), in-memory basic auth, VFS cache flags, and clean unmount.
- [`ducksdrive/ui/gui_tray.py`](ducksdrive/ui/gui_tray.py): System tray icon (`QSystemTrayIcon`), contextual menus, multi-mount orchestration, live retranslation (including context menus), and OAuth browser flow.
- [`ducksdrive/ui/status_popup.py`](ducksdrive/ui/status_popup.py): Frameless telemetry panel with `+ Add Cloud` onboarding, remote switcher, OAuth/VFS health banners, live speeds, and quick bandwidth/VFS controls.
- [`ducksdrive/ui/popup_widgets.py`](ducksdrive/ui/popup_widgets.py): Rolling speed chart (`QPainter`), per-file transfer/recent items, async quota worker (`QuotaWorkerThread`), and in-app release notes dialog (`show_release_notes_dialog`).
- [`ducksdrive/ui/new_remote_dialog.py`](ducksdrive/ui/new_remote_dialog.py): Provider-aware new cloud wizard (3 Google Drive auth modes, `rclone crypt`, S3 presets, `remote_path`, WebDAV, SMB, B2, Mega, FTP/SFTP).
- [`ducksdrive/ui/turbo_transfer_dialog.py`](ducksdrive/ui/turbo_transfer_dialog.py): Parallel Turbo Transfer dialog and worker (`rclone copy` multi-stream) bypassing FUSE sequential bottlenecks.
- [`ducksdrive/ui/log_viewer.py`](ducksdrive/ui/log_viewer.py): Real-time diagnostic log viewer with level filtering, instant search, clipboard export, and sanitized `.zip` diagnostic bundle.
- [`ducksdrive/ui/remote_settings_dialog.py`](ducksdrive/ui/remote_settings_dialog.py): Per-remote preferences dialog (custom mount paths, `remote_path`, profiles/cache, asymmetric bwlimit, Drive Client ID, read-only defaults, extra flags).
- [`ducksdrive/ui/settings_dialog.py`](ducksdrive/ui/settings_dialog.py): 3-tab global preferences dialog (context menu toggle, bwlimit, VFS SSD cache, `rclone.conf` encryption, System Environment diagnostics card, themes, language, and update checks).
- [`ducksdrive/system/notifications.py`](ducksdrive/system/notifications.py): Asynchronous desktop notifications (D-Bus `org.freedesktop.Notifications`, `notify-send`, and tray fallback).
- [`ducksdrive/system/power_monitor.py`](ducksdrive/system/power_monitor.py): Sleep/Wake monitor listening to `systemd-logind` `PrepareForSleep` via `QtDBus` for automatic reconnection after suspend.
- [`ducksdrive/system/updater.py`](ducksdrive/system/updater.py): Asynchronous GitHub release update checker with 24-hour cache, zero-quota `/releases/latest` + `/releases.atom` fallback on `403`/`429`/`5xx`, and semver comparisons.
- [`ducksdrive/core/rclone_stats.py`](ducksdrive/core/rclone_stats.py): RC API polling (`/core/stats`, `/core/transferred`), transfer telemetry parser, and ETA calculator.
- [`ducksdrive/core/rclone_config.py`](ducksdrive/core/rclone_config.py): Remote listing, `rclone.conf` parser, OAuth health check, connection tests, public links, and OAuth reconnect.
- [`ducksdrive/core/rclone_settings.py`](ducksdrive/core/rclone_settings.py): Atomic JSON preference manager, initial locale resolver, size parser, system dark/light mode detection, and RC port lifecycle.
- [`ducksdrive/system/filemanager_integration.py`](ducksdrive/system/filemanager_integration.py): Sidebar bookmarks (Dolphin `.bak` + GTK), Dolphin/Nautilus/Nemo context menus, Flatpak host paths & clipboard fallback, and CLI environment diagnostics.
- [`ducksdrive/system/keyring_manager.py`](ducksdrive/system/keyring_manager.py): Desktop Secret Service / `secret-tool` integration and GUI encryption/decryption for `rclone.conf`.
- [`ducksdrive/system/vfs_inhibitor.py`](ducksdrive/system/vfs_inhibitor.py): `systemd-inhibit` shutdown/sleep guard while VFS write-back uploads are pending.
- [`ducksdrive/i18n.py`](ducksdrive/i18n.py): Lightweight internationalization engine (PT-BR / EN-US) with first-boot system locale detection.
- [`ducksdrive/resources.py`](ducksdrive/resources.py): Centralized asset and package path resolution across checkout, AppImage, Flatpak, and system installs.

### Requirements & Installation
Requires Linux with FUSE3 and rclone 1.63+. Native packages need Python 3.10+ and PySide6 6.6+.
Download `.pkg.tar.zst` (Arch), `.deb` (Debian/Ubuntu), `.flatpak`, or portable `.AppImage` from [GitHub Releases](https://github.com/Patopatetico2-lab/ducksdrive/releases), or run `./install.sh`.

### Contributing
We welcome contributions! Please read our **[Contributing Guide (CONTRIBUTING.md)](CONTRIBUTING.md)** for local environment setup, running tests with `pytest`, linting with `ruff`, and submitting Pull Requests.
For security concerns, please review **[SECURITY.md](SECURITY.md)**.
</details>
