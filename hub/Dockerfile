# airlie hub — container image.
# Self-contained: the hub is its own npm package with its own lockfile (hub/ is not an
# npm/pnpm workspace), so the build context is hub/ and nothing above it is needed.
# Node 24 to match engines.node "24.x" — NOT the 26 that dev boxes run.
FROM node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY tsconfig.build.json tsconfig.json ./
COPY src ./src
RUN npm run build

FROM node:24-alpine AS runtime
ENV NODE_ENV=production \
    PORT=8787 \
    HOST=0.0.0.0
WORKDIR /app
COPY --from=build /app/node_modules ./node_modules
COPY --from=build /app/dist ./dist
COPY package.json ./
# run as the unprivileged node user (uid 1000); nothing here binds <1024
USER node
EXPOSE 8787
# alpine base has no curl/wget, so health-check through node itself
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:8787/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"
CMD ["node", "dist/index.js"]
