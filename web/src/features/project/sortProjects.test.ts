import { describe, expect, it } from 'vitest';
import { sortProjects } from './sortProjects';

const rows = [
  { id: 'b', name: '轴座 10', code: 'P-10', updated_at: '2026-10-17T10:00:00+08:00' },
  { id: 'a', name: '轴座 2', code: 'P-2', updated_at: '2026-10-17T03:00:00Z' },
  { id: 'c', name: '轴座 1', code: 'P-1', updated_at: '2026-10-16T23:00:00Z' },
];
describe('项目列表排序', () => {
  it('按实际时间排序并保留原输入顺序', () => {
    expect(sortProjects(rows, 'updated', 'zh-CN').map(p => p.id)).toEqual(['a', 'b', 'c']);
    expect(rows.map(p => p.id)).toEqual(['b', 'a', 'c']);
  });
  it('名称和编号里的数字按自然顺序排列', () => {
    for (const sort of ['name', 'code'] as const) {
      expect(sortProjects(rows, sort, 'zh-CN').map(p => p.id)).toEqual(['c', 'a', 'b']);
    }
  });
  it('相同时间和编号用 ID 稳定排序，空列表仍为空', () => {
    const same = rows.map(p => ({ ...p, code: 'P', updated_at: rows[0].updated_at }));
    expect(sortProjects(same, 'updated', 'en-US').map(p => p.id)).toEqual(['a', 'b', 'c']);
    expect(sortProjects([], 'updated', 'en-US')).toEqual([]);
  });
});
