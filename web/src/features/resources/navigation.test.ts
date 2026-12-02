import { describe, expect, it } from 'vitest';
import { catalogNeighbors } from './navigation';

describe('资料连续预览', () => {
  const rows = [{ key: 'project-b:file-3' }, { key: 'project-a:file-1' }, { key: 'project-a:file-2' }];
  it('按筛选结果的顺序跨项目查找相邻项，不按名称重新排序', () => {
    expect(catalogNeighbors(rows, rows[1].key)).toEqual({ index: 1, total: 3, previous: rows[0].key, next: rows[2].key });
  });
  it('首尾不循环，也不产生越界对象', () => {
    expect(catalogNeighbors(rows, rows[0].key).previous).toBeNull();
    expect(catalogNeighbors(rows, rows[2].key).next).toBeNull();
  });
  it('外部链接不在当前过滤结果时不跳到无关资料', () => {
    expect(catalogNeighbors(rows, 'filtered-out')).toEqual({ index: -1, total: 3, previous: null, next: null });
    expect(catalogNeighbors([], null)).toEqual({ index: -1, total: 0, previous: null, next: null });
  });
});
