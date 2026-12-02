import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiMessage, AiOperation } from '../../api/assistant';
import { holdSkeleton, initialAssemblyOperation, positionMessages, revealSkeleton, trackMessageScroll, type MessageScrollPosition } from './MessageList';

const operation = (id: string, patch: Partial<AiOperation> = {}): AiOperation => ({
  id, status: 'succeeded', result: { kind: 'assembly', cad_result: { object_type: 'assembly', object_id: 'cart', version_id: id } }, ...patch,
}) as AiOperation;
const message = (kind: AiMessage['kind'], operation_id: string | null = null): AiMessage => ({
  kind, operation_id, role: kind === 'request' ? 'user' : 'assistant',
}) as AiMessage;
const detail = (messages: AiMessage[], operations: AiOperation[]): Pick<AiConversationDetail, 'messages' | 'operations'> => ({ messages, operations });

describe('initial conversation result selection', () => {
  it('selects the newest saved assembly in the latest exchange, regardless of operation array order', () => {
    expect(initialAssemblyOperation(detail([
      message('request'), message('operation', 'old'), message('operation', 'new'), message('answer', 'new'),
    ], [operation('new'), operation('old')]))).toBe('new');
  });

  it('does not jump over a newer user request or failure to show an older result', () => {
    expect(initialAssemblyOperation(detail([message('operation', 'old'), message('request')], [operation('old')]))).toBeNull();
    expect(initialAssemblyOperation(detail([message('operation', 'old'), message('operation', 'failed')], [
      operation('old'), operation('failed', { status: 'failed' }),
    ]))).toBeNull();
  });

  it('keeps live work at the latest message and requires a saved assembly', () => {
    const messages = [message('request'), message('operation', 'saved')];
    expect(initialAssemblyOperation(detail(messages, [operation('saved'), operation('live', { status: 'running' })]))).toBeNull();
    expect(initialAssemblyOperation(detail(messages, [operation('saved', { result: null })]))).toBeNull();
  });
});

function viewport() {
  let top = 0;
  const events = new EventTarget();
  return {
    scrollHeight: 1000, clientHeight: 302,
    addEventListener: events.addEventListener.bind(events),
    removeEventListener: events.removeEventListener.bind(events),
    dispatchEvent: events.dispatchEvent.bind(events),
    get scrollTop() { return top; },
    set scrollTop(value: number) { top = Math.max(0, Math.min(value, this.scrollHeight - this.clientHeight)); },
    getBoundingClientRect: () => ({ top: 258 }) as DOMRect,
  };
}
function savedPosition(host: ReturnType<typeof viewport>, offset = 400) {
  return () => ({ top: 258 + offset - host.scrollTop, previewTop: 258 + offset + 40 - host.scrollTop, previewBottom: 258 + offset + 220 - host.scrollTop });
}

describe('conversation entry scroll position', () => {
  it('uses the actual scroll host to resume following at the bottom and stops listening on cleanup', () => {
    const host = viewport();
    const state: MessageScrollPosition = { conversationId: 'conversation', follow: false };
    const stop = trackMessageScroll(host, state);
    host.scrollTop = host.scrollHeight;
    host.dispatchEvent(new Event('scroll'));
    expect(state.follow).toBe(true);
    host.scrollHeight += 100;
    positionMessages(host, state, 'conversation');
    expect(host.scrollTop).toBe(798);
    host.scrollTop = 80;
    host.dispatchEvent(new Event('scroll'));
    expect(state.follow).toBe(false);
    stop();
    host.scrollTop = host.scrollHeight;
    host.dispatchEvent(new Event('scroll'));
    expect(state.follow).toBe(false);
  });

  it('brings the saved model heading and preview into a short mobile viewport', () => {
    const host = viewport();
    const state: MessageScrollPosition = { conversationId: null, follow: true };
    positionMessages(host, state, 'conversation', savedPosition(host));
    const bounds = savedPosition(host)();
    expect(bounds.top).toBe(270);
    expect(bounds.previewTop).toBeGreaterThanOrEqual(258);
    expect(bounds.previewBottom).toBeLessThanOrEqual(560);
    expect(state.follow).toBe(false);
  });

  it('retains the ordinary bottom position when the result is already visible', () => {
    const host = viewport();
    const state: MessageScrollPosition = { conversationId: null, follow: true };
    positionMessages(host, state, 'conversation', savedPosition(host, 750));
    expect(host.scrollTop).toBe(698);
    expect(state.follow).toBe(true);
  });

  it('does not pull a positioned or manually scrolled reader around on refresh', () => {
    const host = viewport();
    const state: MessageScrollPosition = { conversationId: null, follow: true };
    positionMessages(host, state, 'conversation', savedPosition(host));
    const initial = host.scrollTop;
    host.scrollHeight += 300;
    positionMessages(host, state, 'conversation', savedPosition(host));
    expect(host.scrollTop).toBe(initial);
    host.scrollTop = 80;
    state.follow = false;
    positionMessages(host, state, 'conversation', savedPosition(host));
    expect(host.scrollTop).toBe(80);
  });

  it('follows new messages at the bottom and resets entry behavior when switching conversations', () => {
    const host = viewport();
    const state: MessageScrollPosition = { conversationId: null, follow: true };
    positionMessages(host, state, 'live');
    expect(host.scrollTop).toBe(698);
    host.scrollHeight += 100;
    positionMessages(host, state, 'live');
    expect(host.scrollTop).toBe(798);
    state.follow = false;
    positionMessages(host, state, 'saved', savedPosition(host));
    expect(savedPosition(host)().top).toBe(270);
  });
});

// R17-18: a 390 x 844 phone's log was about 190px tall below the journey navigator and the composer
function phoneLog(clientHeight = 190) {
  let top = 0;
  const events = new EventTarget();
  return {
    scrollHeight: 2000, clientHeight,
    addEventListener: events.addEventListener.bind(events),
    removeEventListener: events.removeEventListener.bind(events),
    dispatchEvent: events.dispatchEvent.bind(events),
    get scrollTop() { return top; },
    set scrollTop(value: number) { top = Math.max(0, Math.min(value, this.scrollHeight - this.clientHeight)); },
    getBoundingClientRect: () => ({ top: 258 }) as DOMRect,
  };
}
/** A skeleton row `from`-`to` px below the log's content top, as the log scrolled. */
function skeletonAt(host: ReturnType<typeof phoneLog>, from: number, to: number) {
  return { getBoundingClientRect: () => ({ top: 258 + from - host.scrollTop, bottom: 258 + to - host.scrollTop }) as DOMRect };
}

describe('the request skeleton on entry (R17-18)', () => {
  it('scrolls a skeleton painted below a short log into view', () => {
    const host = phoneLog();
    const skeleton = skeletonAt(host, 250, 330);
    revealSkeleton(host, skeleton);
    const box = skeleton.getBoundingClientRect();
    expect(box.bottom).toBe(258 + 190 - 8);
    expect(box.top).toBeGreaterThanOrEqual(258);
  });

  it('leaves a visible skeleton where it is', () => {
    const host = phoneLog();
    revealSkeleton(host, skeletonAt(host, 20, 80));
    expect(host.scrollTop).toBe(0);
  });

  it('keeps the top of a skeleton taller than the log in view', () => {
    const host = phoneLog();
    const skeleton = skeletonAt(host, 100, 400);
    revealSkeleton(host, skeleton);
    expect(skeleton.getBoundingClientRect().top).toBe(258 + 8);
  });

  it('does nothing without a skeleton', () => {
    const host = phoneLog();
    host.scrollTop = 40;
    revealSkeleton(host, null);
    expect(host.scrollTop).toBe(40);
  });
});

describe('the skeleton held in view while the log settles (R17-18)', () => {
  // the browser check: revealed at entry in a 314px log, then the composer's upload policy arrived and the log was 279px
  let observed: (() => void) | null = null;
  class FakeResizeObserver {
    constructor(callback: () => void) { observed = callback; }
    observe() {}
    disconnect() { observed = null; }
  }
  afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); observed = null; });

  it('reveals the skeleton again when the log shrinks after entry', () => {
    vi.stubGlobal('ResizeObserver', FakeResizeObserver);
    vi.useFakeTimers();
    const host = phoneLog(314);
    const skeleton = skeletonAt(host, 300, 370);
    revealSkeleton(host, skeleton);
    const stop = holdSkeleton(host, () => skeleton);
    expect(skeleton.getBoundingClientRect().bottom).toBe(258 + 314 - 8);
    host.clientHeight = 279;
    observed!();
    expect(skeleton.getBoundingClientRect().bottom).toBe(258 + 279 - 8);
    stop();
    expect(observed).toBeNull();
  });

  it('stops at the first input of the reader on the log, and after its time', () => {
    vi.stubGlobal('ResizeObserver', FakeResizeObserver);
    vi.useFakeTimers();
    const host = phoneLog(314);
    const skeleton = skeletonAt(host, 300, 370);
    holdSkeleton(host, () => skeleton);
    host.dispatchEvent(new Event('wheel'));
    expect(observed).toBeNull();
    const before = host.scrollTop;
    host.clientHeight = 200;
    expect(host.scrollTop).toBe(before);
    const later = phoneLog(314);
    holdSkeleton(later, () => skeletonAt(later, 300, 370), 3000);
    vi.advanceTimersByTime(3000);
    expect(observed).toBeNull();
  });

  it('does nothing where the browser has no ResizeObserver', () => {
    vi.stubGlobal('ResizeObserver', undefined);
    const host = phoneLog(314);
    const stop = holdSkeleton(host, () => skeletonAt(host, 300, 370));
    expect(host.scrollTop).toBe(0);
    stop();
  });
});
