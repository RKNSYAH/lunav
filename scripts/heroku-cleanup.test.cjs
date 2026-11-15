const { test } = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { dirname, join } = require('node:path');
const { scripts } = require('../package.json');

test('Heroku cleanup removes only build tools and can run twice', (t) => {
  const directory = mkdtempSync(join(tmpdir(), 'lunav-heroku-cleanup-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const disposable = ['frontend/node_modules/tool.js', 'frontend/.svelte-kit/output/server.js'];
  const retained = [
    'frontend/build/200.html',
    'frontend/build/cesium/Assets/asset.json',
    'frontend/src/routes/+page.svelte',
    'backend/data/terrain.tif',
    'backend/kernel/spk/de440s.bsp',
  ];
  for (const path of [...disposable, ...retained]) {
    mkdirSync(dirname(join(directory, path)), { recursive: true });
    writeFileSync(join(directory, path), 'fixture');
  }
  for (let run = 0; run < 2; run++) {
    execFileSync(scripts['heroku-cleanup'], { cwd: directory, shell: true });
    for (const path of disposable) assert.equal(existsSync(join(directory, path)), false, path);
    for (const path of retained) assert.equal(existsSync(join(directory, path)), true, path);
  }
});
