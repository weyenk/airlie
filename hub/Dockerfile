# airlie hub — container image.
# Self-contained: the hub is its own npm package with its own lockfile (hub/ is not an
# npm/pnpm workspace), so the build context is hub/ and nothing above it is needed.
# Node 24 to match engines.node "24.x" — NOT the 26 that dev boxes run.
# rootDir is set in tsconfig.build.json because TypeScript 6 requires it when emitting, and
# the emit has two roots (src/ and api/) with a shared common dir of "." — matching Vercel's
# output layout. Container entrypoint is dist/src/index.js, not dist/index.js.
FROM node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY tsconfig.build.json tsconfig.json ./
COPY src ./src
COPY api ./api
RUN npm run build

FROM node:24-alpine AS runtime
ENV NODE_ENV=production \
    PORT=8787 \
    HOST=0.0.0.0
WORKDIR /app
COPY --from=build /app/node_modules ./node_modules
COPY --from=build /app/dist ./dist
COPY package.json ./
COPY migrations ./migrations
COPY scripts ./scripts
# run as the unprivileged node user (uid 1000); nothing here binds <1024
USER node
EXPOSE 8787
# alpine base has no curl/wget, so health-check through node itself
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:8787/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"
CMD ["node", "dist/src/index.js"]
