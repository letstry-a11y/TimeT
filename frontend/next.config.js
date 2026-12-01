const createNextIntlPlugin = require('next-intl/plugin');
const { createHash } = require('node:crypto');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const withNextIntl = createNextIntlPlugin('./src/i18n/request.ts');

// Keep previous worklet files available to clients that still have an older page open.
const recorder = 'recorder.05f8645cdf21a90d0c51efd6c8ad74c15cc3b457731b034dd29e4104f1479ba1.js';
const bytes = readFileSync(path.join(__dirname, 'public', 'audio', recorder));
if (recorder !== 'recorder.' + createHash('sha256').update(bytes).digest('hex') + '.js') {
  throw new Error('Name the new AudioWorklet file with its SHA-256 digest before building.');
}
const nextConfig = {
  output: 'export',
  env: { NEXT_PUBLIC_RECORDER_PATH: '/audio/' + recorder },
  images: { unoptimized: true },
}
module.exports = withNextIntl(nextConfig);
