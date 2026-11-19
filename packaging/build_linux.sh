#!/usr/bin/env bash
# Gera o executável do Linux em dist/MonitorInternet/MonitorInternet
# Requisitos: uv (https://docs.astral.sh/uv/) e, para ler o Wi-Fi, o pacote "iw" ou o NetworkManager.
# Uso (na pasta do projeto):  bash packaging/build_linux.sh
set -euo pipefail
cd "$(dirname "$0")/.."
uv sync
uv run python packaging/make_icons.py
uv run pyinstaller packaging/monitor-internet.spec --noconfirm --distpath dist --workpath build

# Atalho no menu de aplicativos do usuário (opcional).
if [ "${1:-}" = "--install" ]; then
  dest="$HOME/.local/opt/monitor-internet"
  rm -rf "$dest" && mkdir -p "$(dirname "$dest")"
  cp -r dist/MonitorInternet "$dest"
  cp packaging/icon.png "$dest/icon.png"
  mkdir -p "$HOME/.local/share/applications"
  cat > "$HOME/.local/share/applications/monitor-internet.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Monitor de Internet
Comment=Monitora a conexão de internet e o Wi-Fi
Exec="$dest/MonitorInternet"
Icon=$dest/icon.png
Terminal=false
Categories=Network;Utility;
EOF
  echo "Instalado em $dest (atalho criado no menu de aplicativos)."
fi
echo "Pronto: dist/MonitorInternet/MonitorInternet"
