// Mint or revoke a narrowly scoped GitHub App installation token for proof landing.
// Adapted from open-goat/pequalnp-proofs (.github/scripts/land-app-token.mjs, Apache 2.0).
// Standard library only (node:crypto and built-in fetch): a job holding the App private key
// runs zero third-party packages.
//
// Mint mode (default):
//   IN:  LAND_APP_ID (digits), LAND_APP_KEY (PEM private key), GITHUB_REPOSITORY (owner/name),
//        optional LAND_TOKEN_SCOPE = 'push' (default) | 'merge' | 'retry'
//   OUT: raw installation token on stdout and nothing else.
//
// Revoke mode (--revoke):
//   IN:  raw installation token on stdin (never via argv).
//   OUT: nothing on stdout; calls DELETE /installation/token.
//
// Every failure prints one fixed line to stderr (at most an HTTP status, never a body, key,
// JWT, or token) and exits 3.
import { createSign } from 'node:crypto';
import { readFileSync, realpathSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const DEFAULT_API = 'https://api.github.com';
const USER_AGENT = 'PEqualBQP-Land/1';
const TOKEN_RE = /^[A-Za-z0-9_.-]{20,4096}$/;
const APP_ID_RE = /^[0-9]{1,12}$/;
const REPO_RE = /^([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+)$/;
const PEM_RE = /^-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/;

export const SCOPES = Object.freeze({
  push: Object.freeze({ contents: 'write' }),
  merge: Object.freeze({
    contents: 'write',
    pull_requests: 'write',
    statuses: 'read',
    administration: 'read',
  }),
  retry: Object.freeze({ actions: 'write' }),
});

export class TokenFault extends Error {
  constructor(reason) {
    super(reason);
    this.name = 'TokenFault';
  }
}

export function scopePermissions(scope = 'push') {
  const name = scope || 'push';
  if (!Object.prototype.hasOwnProperty.call(SCOPES, name)) {
    throw new TokenFault('unsupported LAND_TOKEN_SCOPE');
  }
  return { ...SCOPES[name] };
}

export function parseRepository(repo) {
  const m = REPO_RE.exec(repo || '');
  if (!m) throw new TokenFault('GITHUB_REPOSITORY is not owner/name');
  return { owner: m[1], name: m[2], fullName: `${m[1]}/${m[2]}` };
}

export function buildJwt(appId, pemKey, nowSeconds = Math.floor(Date.now() / 1000)) {
  if (!APP_ID_RE.test(appId || '')) {
    throw new TokenFault('LAND_APP_ID is missing or not a number');
  }
  if (!PEM_RE.test((pemKey || '').trim())) {
    throw new TokenFault('LAND_APP_KEY is missing or not a PEM private key');
  }
  const b64 = (obj) => Buffer.from(JSON.stringify(obj)).toString('base64url');
  const header = b64({ alg: 'RS256', typ: 'JWT' });
  const claims = b64({ iat: nowSeconds - 60, exp: nowSeconds + 540, iss: appId });
  try {
    const signer = createSign('RSA-SHA256');
    signer.update(`${header}.${claims}`);
    const sig = signer.sign(pemKey).toString('base64url');
    return `${header}.${claims}.${sig}`;
  } catch {
    throw new TokenFault('the key could not sign');
  }
}

export function verifyMinted(payload, expectedPerms, expectedFullName) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new TokenFault('mint response is not an object');
  }
  const perms = payload.permissions;
  if (!perms || typeof perms !== 'object' || Array.isArray(perms)) {
    throw new TokenFault('mint response is missing permissions');
  }
  for (const [k, v] of Object.entries(expectedPerms)) {
    if (perms[k] !== v) {
      throw new TokenFault(`minted token lacks ${k}: ${v}`);
    }
  }
  for (const [k, v] of Object.entries(perms)) {
    if (Object.prototype.hasOwnProperty.call(expectedPerms, k)) continue;
    if (k === 'metadata' && v === 'read') continue;
    throw new TokenFault('minted token carries unexpected permissions');
  }
  const repos = payload.repositories;
  if (!Array.isArray(repos) || repos.length !== 1 || repos[0]?.full_name !== expectedFullName) {
    throw new TokenFault('minted token is not scoped to this one repository');
  }
  if (typeof payload.token !== 'string' || !TOKEN_RE.test(payload.token)) {
    throw new TokenFault('minted token has an unexpected form');
  }
  return payload.token;
}

export async function mintToken({
  appId,
  pemKey,
  repository,
  scope = 'push',
  apiBase = DEFAULT_API,
  fetchImpl = fetch,
  nowSeconds = Math.floor(Date.now() / 1000),
}) {
  const expectedPerms = scopePermissions(scope);
  const { owner, name, fullName } = parseRepository(repository);
  const jwt = buildJwt(appId, pemKey, nowSeconds);
  const baseHeaders = {
    authorization: `Bearer ${jwt}`,
    accept: 'application/vnd.github+json',
    'x-github-api-version': '2022-11-28',
    'user-agent': USER_AGENT,
  };
  const call = async (path, label, init = {}) => {
    try {
      return await fetchImpl(`${apiBase}${path}`, {
        ...init,
        headers: { ...baseHeaders, ...(init.headers || {}) },
        redirect: 'error',
        signal: AbortSignal.timeout(30000),
      });
    } catch {
      throw new TokenFault(`${label} request failed`);
    }
  };

  const r1 = await call(`/repos/${owner}/${name}/installation`, 'installation');
  if (r1.status !== 200) {
    throw new TokenFault(`installation lookup answered ${r1.status}`);
  }
  const instBody = await r1.json().catch(() => null);
  const instId = instBody?.id;
  if (!Number.isInteger(instId) || instId <= 0) {
    throw new TokenFault('no installation id for this repository');
  }

  const r2 = await call(`/app/installations/${instId}/access_tokens`, 'token mint', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ repositories: [name], permissions: expectedPerms }),
  });
  if (r2.status !== 201) {
    throw new TokenFault(`token mint answered ${r2.status}`);
  }
  const mintBody = await r2.json().catch(() => null);
  return verifyMinted(mintBody, expectedPerms, fullName);
}

export async function revokeToken(token, { apiBase = DEFAULT_API, fetchImpl = fetch } = {}) {
  const cleaned = (token || '').trim();
  if (!TOKEN_RE.test(cleaned)) {
    throw new TokenFault('revoke token has an unexpected form');
  }
  let res;
  try {
    res = await fetchImpl(`${apiBase}/installation/token`, {
      method: 'DELETE',
      headers: {
        authorization: `Bearer ${cleaned}`,
        accept: 'application/vnd.github+json',
        'x-github-api-version': '2022-11-28',
        'user-agent': USER_AGENT,
      },
      redirect: 'error',
      signal: AbortSignal.timeout(15000),
    });
  } catch {
    throw new TokenFault('revoke request failed');
  }
  if (res.status !== 204 && res.status !== 401) {
    throw new TokenFault(`revoke answered ${res.status}`);
  }
}

async function main(argv) {
  try {
    if (argv.length === 1 && argv[0] === '--revoke') {
      const token = readFileSync(0, 'utf8');
      await revokeToken(token);
      return;
    }
    if (argv.length !== 0) {
      throw new TokenFault('unexpected arguments');
    }
    const token = await mintToken({
      appId: process.env.LAND_APP_ID || '',
      pemKey: process.env.LAND_APP_KEY || '',
      repository: process.env.GITHUB_REPOSITORY || '',
      scope: process.env.LAND_TOKEN_SCOPE || 'push',
    });
    process.stdout.write(token);
  } catch (err) {
    const why = err instanceof TokenFault ? err.message : 'unexpected failure';
    process.stderr.write(`FAULT: land-app-token: ${why}\n`);
    process.exit(3);
  }
}

const isMain =
  Boolean(process.argv[1]) &&
  realpathSync(fileURLToPath(import.meta.url)) === realpathSync(process.argv[1]);

if (isMain) {
  await main(process.argv.slice(2));
}
