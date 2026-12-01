const { spawnSync } = require('node:child_process');
const path = require('node:path');

const manifest = require.resolve('serve/package.json');
const binary = path.resolve(path.dirname(manifest), require(manifest).bin.serve);
const result = spawnSync(process.execPath, [binary, 'out', '--no-clipboard', '--no-port-switching', ...process.argv.slice(2)], {
  stdio: 'inherit',
  env: {
    ...process.env,
    PORT: process.env.PORT || process.env.WEB_PORT || '3000',
    NO_UPDATE_CHECK: '1',
  },
});
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
