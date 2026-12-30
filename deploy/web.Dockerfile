FROM node:22-bookworm-slim AS frontend
WORKDIR /web
COPY pdf_system/frontend/package.json pdf_system/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY pdf_system/frontend/ ./
RUN npm run build

FROM nginx:stable-alpine
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=frontend /web/dist/ /usr/share/nginx/html/
