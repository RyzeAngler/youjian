#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
port=${YOUJIAN_PORT:-8765}
url="http://127.0.0.1:$port"

command -v node >/dev/null || { echo "请先安装 Node.js 22 LTS 和 npm。" >&2; exit 1; }

# Only start a server if the requested port is available.
port_state=$(node --input-type=module - "$port" <<'JS'
import { createServer } from 'node:net';
import { once } from 'node:events';

const port = Number(process.argv[2]);
if (!/^[1-9]\d*$/.test(process.argv[2]) || port > 65535) {
  console.error('YOUJIAN_PORT 应为 1 到 65535 的整数。');
  process.exit(1);
}
const server = createServer();
try {
  server.listen(port, '127.0.0.1');
  await once(server, 'listening');
  server.close();
  console.log('available');
} catch (error) {
  if (error.code !== 'EADDRINUSE') throw error;
  const origin = 'http://127.0.0.1:' + port;
  const options = { signal: AbortSignal.timeout(2000), redirect: 'error' };
  try {
    const spec = await (await fetch(origin + '/openapi.json', options)).json();
    if (spec.info?.title === '又见' && spec.paths?.['/api/v1/conversations']) {
      const page = await fetch(origin, options);
      if (page.ok && page.headers.get('content-type')?.includes('text/html')) {
        console.log('running');
        process.exit(0);
      }
    }
  } catch { /* The listener may be another application. */ }
  console.error('端口 ' + port + ' 已被占用，请通过 YOUJIAN_PORT 指定空闲端口。');
  process.exit(1);
}
JS
)
if [[ $port_state == running ]]; then
  echo "又见已在运行：$url/"
  exit 0
fi

command -v npm >/dev/null || { echo "请先安装 npm。" >&2; exit 1; }
command -v uv >/dev/null || { echo "请先安装 uv。" >&2; exit 1; }

(
  cd frontend
  stamp=node_modules/.youjian-dependencies
  fingerprint=$(cksum package.json package-lock.json)
  if [[ ! -x node_modules/.bin/vite || ! -x node_modules/.bin/tsc || ! -f $stamp || $(cat "$stamp") != "$fingerprint" ]]; then
    npm ci --include=dev --prefer-offline --no-audit --no-fund
    printf '%s\n' "$fingerprint" > "$stamp"
  fi
  npm run build
)

cd backend
echo "正在启动又见：$url/（Ctrl+C 停止）"
exec uv run --locked --no-dev uvicorn youjian.main:app --app-dir src --host 127.0.0.1 --port "$port"
