#!/bin/bash
set -e

echo "=== Updating apt packages ==="
apt-get update
apt-get install -y python3-pip python3-venv nginx certbot python3-certbot-nginx redis-server
systemctl enable --now redis-server

echo "=== Extracting project files ==="
mkdir -p /var/www/easypharma
tar -xzf /tmp/project.tar.gz -C /var/www/easypharma

echo "=== Creating default .env ==="
if [ ! -f /var/www/easypharma/.env ]; then
cat <<EOT > /var/www/easypharma/.env
DJANGO_SECRET_KEY=django-insecure-vps-production-key
DJANGO_DEBUG=False
DATABASE_URL=paste_your_neon_database_url_here
REDIS_URL=redis://127.0.0.1:6379/1
EOT
fi

echo "=== Creating virtual environment ==="
python3 -m venv /var/www/easypharma/venv
/var/www/easypharma/venv/bin/pip install --upgrade pip
/var/www/easypharma/venv/bin/pip install -r /var/www/easypharma/requirements.txt

echo "=== Collecting static files ==="
/var/www/easypharma/venv/bin/python /var/www/easypharma/manage.py collectstatic --noinput

echo "=== Running database migrations ==="
/var/www/easypharma/venv/bin/python /var/www/easypharma/manage.py migrate --noinput

echo "=== Configuring Gunicorn socket ==="
cat <<EOT > /etc/systemd/system/gunicorn.socket
[Unit]
Description=gunicorn socket

[Socket]
ListenStream=/run/gunicorn.sock

[Install]
WantedBy=sockets.target
EOT

echo "=== Configuring Gunicorn service ==="
cat <<EOT > /etc/systemd/system/gunicorn.service
[Unit]
Description=gunicorn daemon
Requires=gunicorn.socket
After=network.target

[Service]
User=root
Group=www-data
WorkingDirectory=/var/www/easypharma
ExecStart=/var/www/easypharma/venv/bin/gunicorn \
          --access-logfile - \
          --workers 4 \
          --worker-class gthread \
          --threads 4 \
          --timeout 60 \
          --bind unix:/run/gunicorn.sock \
          pharmaProject.wsgi:application

[Install]
WantedBy=multi-user.target
EOT

echo "=== Configuring Nginx ==="
cat <<EOT > /etc/nginx/sites-available/easypharma
server {
    listen 80;
    server_name 200.141.7.142;
    client_max_body_size 20m;

    gzip on;
    gzip_vary on;
    gzip_min_length 1024;
    gzip_comp_level 5;
    gzip_types text/css application/javascript text/javascript application/json application/manifest+json image/svg+xml;

    location = /favicon.ico { access_log off; log_not_found off; }
    
    location /static/ {
        alias /var/www/easypharma/staticfiles/;
        access_log off;
        add_header Cache-Control "public, max-age=3600";
    }

    location / {
        include proxy_params;
        proxy_pass http://unix:/run/gunicorn.sock;
    }
}
EOT

echo "=== Enabling Nginx configuration ==="
ln -sf /etc/nginx/sites-available/easypharma /etc/nginx/sites-enabled/
rm -f /etc/nginx/sites-enabled/default

echo "=== Starting and Enabling Services ==="
systemctl daemon-reload
systemctl start gunicorn.socket
systemctl enable gunicorn.socket
systemctl restart gunicorn
systemctl restart nginx

echo "=== Gunicorn Status ==="
systemctl status gunicorn.socket --no-pager
systemctl status gunicorn --no-pager

echo "=== Nginx Status ==="
systemctl status nginx --no-pager

echo "=== Deployment script finished successfully! ==="
