import type { CatalogItem } from './types';

/** 相邻预览严格沿用当前筛选顺序；外部链接不在结果中时不推断相邻项。 */
export function catalogNeighbors(rows: readonly Pick<CatalogItem, 'key'>[], key: string | null) {
  const index = rows.findIndex((row) => row.key === key);
  return {
    index,
    total: rows.length,
    previous: index > 0 ? rows[index - 1].key : null,
    next: index >= 0 && index + 1 < rows.length ? rows[index + 1].key : null,
  };
}
