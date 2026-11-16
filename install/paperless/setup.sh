#!/bin/sh
# Einmalige Einrichtung von Paperless-ngx. Aufruf: sudo sh install/paperless/setup.sh
set -e
D=/srv/paperless
SRC=$(dirname "$(readlink -f "$0")")
UID_I=$(id -u iriscan); GID_I=$(id -g iriscan)
mkdir -p $D/data $D/media $D/export $D/consume
chown -R "$UID_I:$GID_I" $D/data $D/media $D/export $D/consume
chmod 775 $D/consume
cp "$SRC/docker-compose.yml" $D/docker-compose.yml
if [ ! -f $D/.env ]; then
  umask 077
  {
    echo "DB_PASSWORD=$(openssl rand -hex 24)"
    echo "SECRET_KEY=$(openssl rand -hex 32)"
    echo "PAPERLESS_URL=http://$(hostname).fritz.box:8000"
    echo "IRISCAN_UID=$UID_I"
    echo "IRISCAN_GID=$GID_I"
  } > $D/.env
  echo ".env mit neuen Schluesseln angelegt"
else
  echo ".env besteht schon, bleibt unveraendert"
fi
cd $D && docker-compose pull && docker-compose up -d
echo "Fertig. Weboberflaeche: http://$(hostname):8000"
