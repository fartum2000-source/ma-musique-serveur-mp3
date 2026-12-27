#!/data/data/com.termux/files/usr/bin/bash
# Serveur MP3 de Ma musique sur un téléphone Android, dans l'application Termux. Mode d'emploi : SERVEUR_REDMI.txt.
#   bash serveur_redmi.sh : installe ce qu'il faut et met le serveur en route
#   ensuite : mp3 etat, mp3 demarrer, mp3 arreter, mp3 journal
DOSSIER="$HOME/serveur-mp3"
BOOT="$HOME/.termux/boot/serveur-mp3"
ICI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

repond() { curl -s -m 3 http://127.0.0.1:8765/health >/dev/null; }
# Le numéro du gardien, vérifié : après un redémarrage du téléphone, un autre programme peut porter le même.
gardien() {
  local n; n=$(cat "$DOSSIER/gardien.pid" 2>/dev/null) || return 1
  tr '\0' ' ' < "/proc/$n/cmdline" 2>/dev/null | grep -q 'serveur_redmi.sh garder' && echo "$n"
}
mettre_a_jour() {
  apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::=--force-confold full-upgrade
}

# La boucle qui tourne en arrière-plan. Chaque nuit à 4 h 30 le serveur s'arrête : il est mis à jour, puis relancé.
garder() {
  gardien >/dev/null && exit 0
  cd "$DOSSIER" || exit 1
  echo $$ > gardien.pid
  termux-wake-lock
  # Le nom montré dans le site : pour Android, l'appareil s'appelle toujours « localhost ».
  MP3_NOM=$(getprop ro.product.marketname); export MP3_NOM="${MP3_NOM:-$(getprop ro.product.model)}"
  trap 'kill "$serveur" 2>/dev/null; rm -f gardien.pid; termux-wake-unlock; exit 0' TERM
  while :; do
    # server_mp3.py lit aussi cette date : comme elle est récente, il ne tente pas sa propre mise à jour, faite pour Windows.
    if [ -z "$(find derniere_maj.txt -mmin -720 2>/dev/null)" ]; then
      mettre_a_jour > mise-a-jour.txt 2>&1
      date > derniere_maj.txt
    fi
    python server_mp3.py --h24 &
    serveur=$!
    wait "$serveur"
    sleep 5 & wait $!
  done
}

demarrer() {
  gardien >/dev/null || { nohup bash "$DOSSIER/serveur_redmi.sh" garder </dev/null >/dev/null 2>&1 & }
  for _ in $(seq 40); do
    repond && { echo "C'est en marche : http://127.0.0.1:8765"; return; }
    sleep 1
  done
  echo "Le serveur ne répond pas. Tape « mp3 journal » et envoie-moi ce qui s'affiche."; return 1
}

arreter() {
  local n; n=$(gardien) && kill "$n"
  for _ in $(seq 20); do gardien >/dev/null || repond || { echo "Le serveur est arrêté. Pour le relancer : mp3 demarrer"; return; }; sleep 0.5; done
  echo "Le serveur ne s'arrête pas. Redémarre le téléphone."; return 1
}

installer() {
  case "$PREFIX" in *com.termux*) ;; *) echo "Ce fichier se lance dans l'application Termux, sur le téléphone."; exit 1 ;; esac
  echo "1/3  Mise à jour de Termux (quelques minutes, laisse l'écran allumé)..."
  mettre_a_jour || { echo "Impossible. Vérifie la connexion Internet puis relance la même commande."; exit 1; }
  echo "2/3  Installation du serveur..."
  # deno lit les pages de YouTube pour yt-dlp ; il n'existe pas pour les téléphones 32 bits, où Node.js le remplace.
  case "$(dpkg --print-architecture)" in aarch64 | x86_64) js=deno ;; *) js=nodejs-lts ;; esac
  DEBIAN_FRONTEND=noninteractive apt-get -y install python ffmpeg "$js" python-yt-dlp yt-dlp-ejs || { echo "Installation impossible. Relance la même commande."; exit 1; }
  mkdir -p "$DOSSIER" "$(dirname "$BOOT")"
  gardien >/dev/null && arreter
  cp "$ICI/server_mp3.py" "$ICI/serveur_redmi.sh" "$DOSSIER/"
  date > "$DOSSIER/derniere_maj.txt"
  printf '#!%s/bin/bash\nexec bash "%s/serveur_redmi.sh" garder\n' "$PREFIX" "$DOSSIER" > "$BOOT"
  printf '#!%s/bin/bash\nexec bash "%s/serveur_redmi.sh" "${1:-etat}"\n' "$PREFIX" "$DOSSIER" > "$PREFIX/bin/mp3"
  chmod +x "$BOOT" "$PREFIX/bin/mp3"
  echo "3/3  Démarrage..."
  demarrer
}

case "${1:-installer}" in
  installer) installer ;;
  garder) garder ;;
  demarrer) demarrer ;;
  arreter) arreter ;;
  etat) if repond; then echo "Le serveur MP3 tourne."; else echo "Le serveur MP3 est arrêté. Pour le lancer : mp3 demarrer"; fi ;;
  journal) tail -n 25 "$DOSSIER/mise-a-jour.txt" "$DOSSIER/journal.txt" 2>/dev/null ;;
  *) echo "Commandes : mp3 etat, mp3 demarrer, mp3 arreter, mp3 journal"; exit 1 ;;
esac
