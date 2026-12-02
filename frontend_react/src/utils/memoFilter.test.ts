import assert from 'node:assert/strict';
import test from 'node:test';
import type {MemoItem} from '../types/api/memo';
import {getMemoCreatorMeta, matchesCreatorScope, pruneSelectedIds, toggleSelectAllIds} from './memoFilter.ts';

const baseMemo = (overrides: Partial<MemoItem>): MemoItem => ({
    memoId: 'm1',
    content: 'sample',
    tag: '',
    isPinned: false,
    createdAt: '2026-12-01T00:00:00Z',
    updatedAt: '2026-12-01T00:00:00Z',
    ...overrides,
});

test('matchesCreatorScope distinguishes user and agent memos accurately', () => {
    const userMemo = baseMemo({memoId: 'u1', creatorType: 'user', creatorId: 'alice', userName: 'Alice'});
    const agentMemo = baseMemo({memoId: 'a1', creatorType: 'agent', creatorId: 'agent-1', creatorName: '菲伦'});
    const legacyAgentMemo = baseMemo({memoId: 'a2', agentName: '海梦'});

    assert.equal(getMemoCreatorMeta(userMemo).isAgent, false);
    assert.equal(getMemoCreatorMeta(agentMemo).isAgent, true);
    assert.equal(getMemoCreatorMeta(legacyAgentMemo).isAgent, true);

    assert.equal(matchesCreatorScope(userMemo, 'all'), true);
    assert.equal(matchesCreatorScope(agentMemo, 'all'), true);
    assert.equal(matchesCreatorScope(userMemo, 'user'), true);
    assert.equal(matchesCreatorScope(agentMemo, 'user'), false);
    assert.equal(matchesCreatorScope(userMemo, 'agent'), false);
    assert.equal(matchesCreatorScope(agentMemo, 'agent'), true);
    assert.equal(matchesCreatorScope(legacyAgentMemo, 'agent'), true);
});

test('toggleSelectAllIds and pruneSelectedIds handle scoped batch selection cleanly', () => {
    let selected = new Set<string>(['u1']);
    selected = toggleSelectAllIds(selected, ['a1', 'a2']);
    assert.deepEqual([...selected].sort(), ['a1', 'a2', 'u1']);

    selected = toggleSelectAllIds(selected, ['a1', 'a2']);
    assert.deepEqual([...selected], ['u1']);

    selected = pruneSelectedIds(new Set(['a1', 'a2', 'deleted']), ['u1', 'a2']);
    assert.deepEqual([...selected], ['a2']);
});
