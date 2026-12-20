FROM caddy:2.8.4-alpine
COPY Caddyfile /etc/caddy/Caddyfile
# Pages link to each other relatively and are served under /static, as in local development.
COPY . /srv/static
RUN rm -f /srv/static/Caddyfile /srv/static/Dockerfile
