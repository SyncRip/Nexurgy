// Model stage preference (task 11-05-model-stage-layout MS-R01): whether the assistant switches to the model stage on
// its own when a model starts being generated. Per browser, like the theme: localStorage `partroute.stage.auto`
// ("off" turns the switch off; anything else, or storage that cannot be read, means on).

import { useCallback, useEffect, useState } from 'react';

export const STAGE_AUTO_KEY = 'partroute.stage.auto';

function readAuto(): boolean {
  try {
    return localStorage.getItem(STAGE_AUTO_KEY) !== 'off';
  } catch {
    return true;
  }
}

export function useStageAutoPref(): [boolean, (on: boolean) => void] {
  const [auto, setState] = useState(readAuto);
  const setAuto = useCallback((on: boolean) => {
    setState(on);
    try {
      localStorage.setItem(STAGE_AUTO_KEY, on ? 'on' : 'off');
    } catch {
      /* ignore */
    }
  }, []);
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === STAGE_AUTO_KEY) setState(e.newValue !== 'off');
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);
  return [auto, setAuto];
}
