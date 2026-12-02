import { useEffect, useState } from 'react';
import { serverNow } from '../../api/serverClock';

/** The server's time now (RC10-A02), advanced every second while `live`. */
export function useServerNow(live: boolean): number {
  const [now, setNow] = useState(serverNow);
  useEffect(() => {
    setNow(serverNow());
    if (!live) return;
    const h = window.setInterval(() => setNow(serverNow()), 1000);
    return () => window.clearInterval(h);
  }, [live]);
  return now;
}
