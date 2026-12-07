import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createVerify, generateKeyPairSync } from 'node:crypto';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import {
  SCOPES,
  TokenFault,
  buildJwt,
  mintToken,
  revokeToken,
  scopePermissions,
  verifyMinted,
} from './land-app-token.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const SCRIPT = join(HERE, 'land-app-token.mjs');
const REPO = 'xi-zhao/pequalbqp-proofs';
const SAMPLE_TOKEN = 'ghs_abcdefghijklmnopqrstuvwxyz0123456789';

const { privateKey, publicKey } = generateKeyPairSync('rsa', {
  modulusLength: 2048,
  privateKeyEncoding: { type: 'pkcs1', format: 'pem' },
  publicKeyEncoding: { type: 'spki', format: 'pem' },
});

function jsonResponse(status, body) {
  return new Response(body === null ? null : JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

test('buildJwt produces a valid RS256 GitHub App JWT', () => {
  const now = 1796626000;
  const jwt = buildJwt('123456', privateKey, now);
  const parts = jwt.split('.');
  assert.equal(parts.length, 3);
  const header = JSON.parse(Buffer.from(parts[0], 'base64url').toString('utf8'));
  const claims = JSON.parse(Buffer.from(parts[1], 'base64url').toString('utf8'));
  assert.deepEqual(header, { alg: 'RS256', typ: 'JWT' });
  assert.deepEqual(claims, { iat: now - 60, exp: now + 540, iss: '123456' });
  const verifier = createVerify('RSA-SHA256');
  verifier.update(`${parts[0]}.${parts[1]}`);
  assert.equal(verifier.verify(publicKey, Buffer.from(parts[2], 'base64url')), true);
});

test('buildJwt rejects invalid appId and PEM key', () => {
  assert.throws(() => buildJwt('abc', privateKey), TokenFault);
  assert.throws(() => buildJwt('', privateKey), TokenFault);
  assert.throws(() => buildJwt('123', 'not-a-pem'), TokenFault);
  assert.throws(() => buildJwt('123', '-----BEGIN RSA PRIVATE KEY-----\nbad\n-----END RSA PRIVATE KEY-----'), TokenFault);
});

test('mintToken enforces exact scope and single repository', async () => {
  for (const [scope, expectedPerms] of Object.entries(SCOPES)) {
    const seen = [];
    const fetchImpl = async (url, init) => {
      seen.push({ url, method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : null });
      assert.equal(init.redirect, 'error');
      if (url.endsWith(`/repos/${REPO}/installation`)) {
        return jsonResponse(200, { id: 9001 });
      }
      if (url.endsWith('/app/installations/9001/access_tokens')) {
        return jsonResponse(201, {
          token: SAMPLE_TOKEN,
          permissions: { ...expectedPerms, metadata: 'read' },
          repositories: [{ full_name: REPO }],
        });
      }
      throw new Error(`unexpected url ${url}`);
    };
    const token = await mintToken({
      appId: '42',
      pemKey: privateKey,
      repository: REPO,
      scope,
      fetchImpl,
    });
    assert.equal(token, SAMPLE_TOKEN);
    assert.deepEqual(seen[1].body, {
      repositories: ['pequalbqp-proofs'],
      permissions: scopePermissions(scope),
    });
  }
});

test('verifyMinted refuses elevated permissions, missing permissions, extra repos, and bad tokens', () => {
  const base = {
    token: SAMPLE_TOKEN,
    permissions: { contents: 'write', metadata: 'read' },
    repositories: [{ full_name: REPO }],
  };
  assert.equal(verifyMinted(base, SCOPES.push, REPO), SAMPLE_TOKEN);
  assert.throws(
    () => verifyMinted({ ...base, permissions: { contents: 'write', workflows: 'write' } }, SCOPES.push, REPO),
    /unexpected permissions/,
  );
  assert.throws(
    () => verifyMinted({ ...base, permissions: { contents: 'read' } }, SCOPES.push, REPO),
    /lacks contents: write/,
  );
  assert.throws(
    () => verifyMinted({ ...base, repositories: [{ full_name: REPO }, { full_name: 'xi-zhao/other' }] }, SCOPES.push, REPO),
    /one repository/,
  );
  assert.throws(
    () => verifyMinted({ ...base, repositories: [{ full_name: 'evil/repo' }] }, SCOPES.push, REPO),
    /one repository/,
  );
  assert.throws(
    () => verifyMinted({ ...base, token: 'short' }, SCOPES.push, REPO),
    /unexpected form/,
  );
});

test('revokeToken sends DELETE /installation/token and accepts 204 or 401', async () => {
  for (const status of [204, 401]) {
    let called = null;
    await revokeToken(SAMPLE_TOKEN, {
      fetchImpl: async (url, init) => {
        called = { url, method: init.method, auth: init.headers.authorization, redirect: init.redirect };
        return new Response(null, { status });
      },
    });
    assert.deepEqual(called, {
      url: 'https://api.github.com/installation/token',
      method: 'DELETE',
      auth: `Bearer ${SAMPLE_TOKEN}`,
      redirect: 'error',
    });
  }
  await assert.rejects(
    () => revokeToken(SAMPLE_TOKEN, { fetchImpl: async () => new Response('secret', { status: 500 }) }),
    /answered 500/,
  );
});

test('CLI exits 3 with fixed message and never leaks secrets to stderr', () => {
  assert.throws(
    () =>
      execFileSync(process.execPath, [SCRIPT], {
        env: {
          LAND_APP_ID: '123',
          LAND_APP_KEY: 'SUPER_SECRET_KEY_VALUE',
          GITHUB_REPOSITORY: REPO,
          LAND_TOKEN_SCOPE: 'merge',
        },
        stdio: 'pipe',
      }),
    (err) => {
      assert.equal(err.status, 3);
      const stderr = err.stderr.toString('utf8');
      assert.match(stderr, /^FAULT: land-app-token: .+\n$/);
      assert.ok(!stderr.includes('SUPER_SECRET_KEY_VALUE'));
      return true;
    },
  );
});
