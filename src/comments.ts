import type { CommentNode, CommentsBundle } from './types';
import { fmtDateTime, timeAgo } from './format';

export type CommentSortMode = 'hn' | 'replies' | 'time_desc' | 'time_asc';

export const COMMENT_SORT_LABELS: Record<CommentSortMode, string> = {
  hn: 'HN 原生顺序（官方 kids 排序）',
  replies: '回复数最多（同级内排序）',
  time_desc: '最新发布（同级内排序）',
  time_asc: '最早发布（同级内排序）',
};

function countDescendants(node: CommentNode, byId: Map<number, CommentNode>, memo: Map<number, number>): number {
  if (memo.has(node.id)) return memo.get(node.id)!;
  let n = 0;
  const kids = node.kids || [];
  for (const k of kids) {
    const child = byId.get(k);
    if (child) n += 1 + countDescendants(child, byId, memo);
  }
  memo.set(node.id, n);
  return n;
}

export function renderCommentTree(
  container: HTMLElement,
  bundle: CommentsBundle,
  storyId: number,
  mode: CommentSortMode,
): void {
  container.innerHTML = '';
  const byId = new Map<number, CommentNode>();
  for (const c of bundle.comments) byId.set(c.id, c);

  const memo = new Map<number, number>();
  const rootKids: number[] = [];
  const rootSet = new Set<number>();
  for (const id of bundle.top_kids_order || []) {
    if (byId.has(id) && !rootSet.has(id)) {
      rootSet.add(id);
      rootKids.push(id);
    }
  }
  for (const c of bundle.comments) {
    if ((c.parent === storyId || c.depth === 0) && !rootSet.has(c.id)) {
      rootSet.add(c.id);
      rootKids.push(c.id);
    }
  }
  // Orphan comments whose parent was not loaded (e.g. outside loaded date window or expired) are placed at top level
  // with their true L-depth badge preserved so no fetched comment is silently dropped.
  const hasLoadedParent = new Set<number>();
  for (const c of bundle.comments) {
    if (byId.has(c.parent)) hasLoadedParent.add(c.id);
  }
  for (const c of bundle.comments) {
    if (!hasLoadedParent.has(c.id) && !rootSet.has(c.id)) {
      rootSet.add(c.id);
      rootKids.push(c.id);
    }
  }

  const childrenFor = (node: CommentNode): CommentNode[] => {
    const base: number[] = [];
    const seen = new Set<number>();
    for (const k of node.kids || []) {
      const ch = byId.get(k);
      if (ch && !seen.has(k)) {
        seen.add(k);
        base.push(k);
      }
    }
    for (const c of bundle.comments) {
      if (c.parent === node.id && !seen.has(c.id)) {
        seen.add(c.id);
        base.push(c.id);
      }
    }
    const arr = base.map((k) => byId.get(k)!).filter(Boolean);
    if (mode === 'replies') {
      arr.sort((a, b) => countDescendants(b, byId, memo) - countDescendants(a, byId, memo) || (a.time || 0) - (b.time || 0));
    } else if (mode === 'time_desc') {
      arr.sort((a, b) => (b.time || 0) - (a.time || 0));
    } else if (mode === 'time_asc') {
      arr.sort((a, b) => (a.time || 0) - (b.time || 0));
    }
    return arr;
  };

  const makeUl = (items: CommentNode[], level: number): HTMLUListElement => {
    const ul = document.createElement('ul');
    ul.className = level === 0 ? 'comment-tree root' : 'comment-tree nested';
    for (const node of items) {
      const li = document.createElement('li');
      li.className = 'comment-item';
      const box = document.createElement('div');
      box.className = node.deleted ? 'comment-box deleted' : 'comment-box';

      const head = document.createElement('div');
      head.className = 'comment-head';

      const authorSpan = document.createElement('span');
      if (node.author && !node.deleted) {
        const a = document.createElement('a');
        a.className = 'comment-author';
        a.href = `https://news.ycombinator.com/user?id=${encodeURIComponent(node.author)}`;
        a.target = '_blank';
        a.rel = 'noopener nofollow';
        a.textContent = node.author;
        authorSpan.appendChild(a);
      } else {
        authorSpan.className = 'muted';
        authorSpan.textContent = node.deleted ? '已删除用户' : (node.author || '匿名');
      }
      head.appendChild(authorSpan);

      const metaSpan = document.createElement('span');
      metaSpan.className = 'comment-meta';
      const timeStr = node.time ? `${fmtDateTime(node.time)}（${timeAgo(node.time)}）` : '时间未知';
      metaSpan.textContent = ` · ${timeStr} · L${node.depth + 1}`;
      head.appendChild(metaSpan);

      if (node.deleted || node.dead) {
        const badge = document.createElement('span');
        badge.className = 'badge-warn';
        badge.textContent = node.deleted ? '已删除' : '已隐藏/失效';
        head.appendChild(badge);
      }

      const linkA = document.createElement('a');
      linkA.className = 'comment-hn-link';
      linkA.href = `https://news.ycombinator.com/item?id=${node.id}`;
      linkA.target = '_blank';
      linkA.rel = 'noopener';
      linkA.textContent = 'HN 原文 ↗';
      head.appendChild(linkA);

      box.appendChild(head);

      const body = document.createElement('div');
      body.className = 'comment-body';
      if (node.deleted && !node.text) {
        body.className = 'comment-body muted';
        body.textContent = '[该评论已被作者或 HN 删除，保留此节点以维持回复上下文]';
      } else {
        body.textContent = node.text || (node.dead ? '[该评论已被标记 dead]' : '');
      }
      box.appendChild(body);

      li.appendChild(box);
      const childNodes = childrenFor(node);
      if (childNodes.length > 0) {
        li.appendChild(makeUl(childNodes, level + 1));
      }
      ul.appendChild(li);
    }
    return ul;
  };

  const roots: CommentNode[] = rootKids.map((k) => byId.get(k)!).filter(Boolean);
  if (roots.length === 0) {
    const empty = document.createElement('div');
    empty.className = 'note';
    empty.textContent = bundle.fetched_count === 0
      ? '当前没有抓取到评论内容（该文章可能评论数为 0，或评论尚未抓取）。可点击上方 HN 原文链接查看实时讨论。'
      : '未找到可展示的根评论。';
    container.appendChild(empty);
    return;
  }

  // Sort root level among themselves only
  if (mode !== 'hn') {
    const sorted = [...roots];
    if (mode === 'replies') sorted.sort((a, b) => countDescendants(b, byId, memo) - countDescendants(a, byId, memo));
    if (mode === 'time_desc') sorted.sort((a, b) => (b.time || 0) - (a.time || 0));
    if (mode === 'time_asc') sorted.sort((a, b) => (a.time || 0) - (b.time || 0));
    container.appendChild(makeUl(sorted, 0));
  } else {
    container.appendChild(makeUl(roots, 0));
  }
}
