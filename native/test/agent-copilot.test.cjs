'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const {test} = require('node:test');

const messages = [{role: 'user', content: 'Previous question'}, {role: 'assistant', content: 'Previous answer'},
  {role: 'user', content: 'Next question'}];

function fixture(overrides = {}) {
  const {createCopilot} = require('../agent-copilot.cjs');
  const seen = {};
  const sdk = {
    RuntimeConnection: {forSpawnedStdio(options) { seen.runtime = options; return {kind: 'spawned-stdio'}; }},
    CopilotClient: class {
      constructor(options) { seen.client = options; }
      async start() { seen.started = true; if (overrides.startError) throw overrides.startError; }
      async createSession(options) {
        seen.session = options;
        await fs.access(options.workingDirectory);
        assert.deepEqual(await fs.readdir(options.workingDirectory), []);
        return {
          permissionModeResult: {success: true, mode: overrides.permissionMode ?? 'manual'},
          async sendAndWait(options, timeout) {
            seen.turn = {options, timeout};
            if (overrides.turnError) throw overrides.turnError;
            return {data: {content: 'Reply ✓'}};
          },
        };
      }
      async stop() { seen.stopped = true; return overrides.stopError ? [overrides.stopError] : []; }
      async forceStop() {
        seen.forceStops = (seen.forceStops ?? 0) + 1;
        if (overrides.forceStopError) throw overrides.forceStopError;
      }
    },
  };
  const env = {HOME: '/example/profile', USERPROFILE: 'C:\\Users\\example', GH_TOKEN: 'test',
    GITHUB_TOKEN: 'test', COPILOT_GITHUB_TOKEN: 'test', Copilot_Cli_Path: 'test',
    COPILOT_HOME: 'test', NODE_OPTIONS: 'test', COPILOT_API_URL: 'test', PATH: 'test'};
  return {seen, copilot: createCopilot({loadSdk: () => { if (overrides.loadError) throw overrides.loadError; return sdk; }, env})};
}

test('sends one text-only turn and tears down its private session', async () => {
  const {copilot, seen} = fixture();
  assert.equal(await copilot({model: 'example-model', messages}), 'Reply ✓');
  assert.equal(seen.session.model, 'example-model');
  assert.match(seen.turn.options.prompt, /Previous question/);
  assert.match(seen.turn.options.prompt, /Previous answer/);
  assert.match(seen.turn.options.prompt, /Next question/);
  assert.deepEqual(Object.keys(seen.turn.options), ['prompt']);
  assert.equal(seen.started, true);
  assert.equal(seen.stopped, true);
  assert.equal(seen.runtime.workingDirectory, seen.session.workingDirectory);
  assert.equal(seen.session.configDirectory, seen.session.workingDirectory);
  await assert.rejects(fs.access(seen.session.workingDirectory), {code: 'ENOENT'});
});

test('disables discovery and every class of tool and denies every permission', async () => {
  const {copilot, seen} = fixture();
  await copilot({model: 'example-model', messages});
  assert.deepEqual(seen.session.tools.availableTools, []);
  assert.deepEqual(seen.session.tools.excludedTools, ['builtin:*', 'mcp:*', 'custom:*']);
  for (const kind of ['shell', 'read', 'write', 'mcp', 'extension-launch', 'unknown']) {
    assert.deepEqual(await seen.session.permissions.onRequest({kind}), {kind: 'user-not-available'});
  }
  assert.equal(seen.session.enableConfigDiscovery, false);
  assert.equal(seen.session.extensions.enabled, false);
  assert.deepEqual(seen.session.hooks, {enableHostHooks: false, enableRepositoryHooks: false});
  assert.equal(seen.session.git.enableHostGitOperations, false);
  assert.equal(seen.session.instructions.skipCustomInstructions, true);
  assert.equal(seen.session.skills.enabled, false);
  assert.equal(seen.session.github.telemetryEnabled, false);
  assert.equal(seen.session.state.infiniteSessions.enabled, false);
  assert.equal(seen.session.cloud, undefined);
});

test('uses stored sign-in and strips inherited credentials and runtime overrides', async () => {
  const {copilot, seen} = fixture();
  await copilot({model: 'example-model', messages});
  assert.deepEqual(seen.client.github, {useLoggedInUser: true});
  assert.ok(!Object.values(seen.runtime.env).includes('test'));
  assert.equal(seen.runtime.env.HOME, '/example/profile');
  assert.equal(seen.runtime.env.USERPROFILE, 'C:\\Users\\example');
  assert.equal(seen.runtime.path, undefined);
  assert.equal(seen.runtime.args, undefined);
});

test('missing SDK or unstartable CLI uses a stable, sanitized error', async () => {
  const hidden = new Error('/private/user/cli cannot start');
  for (const options of [{loadError: hidden}, {startError: hidden}]) {
    const {copilot, seen} = fixture(options);
    await assert.rejects(copilot({messages}), {code: 'COPILOT_UNAVAILABLE',
      message: 'GitHub Copilot is unavailable. Sign in with the GitHub Copilot CLI and try again.'});
    if (seen.runtime) {
      assert.equal(seen.stopped, true);
      await assert.rejects(fs.access(seen.runtime.workingDirectory), {code: 'ENOENT'});
    }
  }
});

test('SDK no-account turn failure maps to the same sanitized error', async () => {
  const error = Object.assign(new Error('This session is not signed in.'), {
    code: -32603, data: {errorType: 'authentication', errorCode: 'no_account'},
  });
  const {copilot, seen} = fixture({turnError: error});
  await assert.rejects(copilot({messages}), (failure) => {
    assert.equal(failure.code, 'COPILOT_UNAVAILABLE');
    assert.equal(failure.cause, undefined);
    return true;
  });
  await assert.rejects(fs.access(seen.runtime.workingDirectory), {code: 'ENOENT'});
});

test('unrelated SDK failures do not expose upstream diagnostics or look like sign-in failures', async () => {
  const {copilot} = fixture({turnError: new Error('Invalid model: private/path')});
  await assert.rejects(copilot({messages}), {code: 'COPILOT_REQUEST_FAILED', message: 'GitHub Copilot request failed.'});
});

test('does not send prompts if the runtime reports a permissive mode', async () => {
  const {copilot, seen} = fixture({permissionMode: 'allow-all'});
  await assert.rejects(copilot({messages}), {code: 'COPILOT_REQUEST_FAILED'});
  assert.equal(seen.turn, undefined);
  assert.equal(seen.stopped, true);
});

test('cleanup retries with forceStop once and does not mask an auth failure', async () => {
  const {copilot, seen} = fixture({turnError: {data: {errorCode: 'no_account'}}, stopError: new Error('stop'),
    forceStopError: new Error('forceStop')});
  await assert.rejects(copilot({messages}), {code: 'COPILOT_UNAVAILABLE'});
  assert.equal(seen.forceStops, 1);
  await assert.rejects(fs.access(seen.runtime.workingDirectory), {code: 'ENOENT'});
});
