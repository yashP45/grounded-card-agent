# Web image: the Next.js demo UI. NEXT_PUBLIC_API_URL and NEXT_BASE_PATH are baked in at
# build time, so they are build args (see docker-compose.yml).
FROM node:22-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
ARG NEXT_PUBLIC_API_URL
ARG NEXT_BASE_PATH=""
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL NEXT_BASE_PATH=$NEXT_BASE_PATH NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM node:22-slim
WORKDIR /app
ARG NEXT_BASE_PATH=""
ENV NODE_ENV=production NEXT_BASE_PATH=$NEXT_BASE_PATH NEXT_TELEMETRY_DISABLED=1
COPY --from=build /app ./
EXPOSE 3000
CMD ["npx", "next", "start", "-p", "3000"]
