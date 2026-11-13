FROM node:22-alpine AS build

WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build


FROM nginx:1.30-alpine

# Only LOCAL_OWNER_TOKEN and WEB_PORT are substituted; nginx's own $variables stay intact.
ENV NGINX_ENVSUBST_FILTER="^(LOCAL_OWNER_TOKEN|WEB_PORT)$" WEB_PORT=8080

RUN rm /etc/nginx/conf.d/default.conf
COPY --chmod=0755 nginx/15-check-settings.sh /docker-entrypoint.d/15-check-settings.sh
COPY nginx/security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /src/dist /usr/share/nginx/html
