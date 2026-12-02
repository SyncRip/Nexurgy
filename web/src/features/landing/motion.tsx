// Motion primitives for the public homepage. Every effect degrades to a static render
// when the OS or <html data-motion="reduced"> asks for reduced motion.
import { animate, motion, useInView, useMotionValue, useTransform } from 'motion/react';
import { useEffect, useRef, type ReactNode } from 'react';
import { prefersReduced } from '../../hooks/useReveal';
import { useReducedMotion } from '../../prefs/ThemeProvider';

export const EASE_OUT = [0.22, 1, 0.36, 1] as const;

export function useLandingReducedMotion(): boolean {
  const media = useReducedMotion();
  return media || prefersReduced();
}

interface RevealProps {
  children: ReactNode;
  className?: string;
  /** Seconds. */
  delay?: number;
  /** Rise distance in px. */
  y?: number;
  /** Play on mount instead of when scrolled into view (hero copy). */
  immediate?: boolean;
  as?: 'div' | 'li' | 'article';
}

/** Fades and lifts its children in once, the first time they enter the viewport. */
export function Reveal({ children, className, delay = 0, y = 22, immediate = false, as = 'div' }: RevealProps) {
  const reduced = useLandingReducedMotion();
  if (reduced) {
    const Tag = as;
    return <Tag className={className}>{children}</Tag>;
  }
  const Comp = motion[as];
  const shown = { opacity: 1, y: 0, filter: 'blur(0px)' };
  return (
    <Comp
      className={className}
      initial={{ opacity: 0, y, filter: 'blur(6px)' }}
      {...(immediate ? { animate: shown } : { whileInView: shown, viewport: { once: true, amount: 0.25 } })}
      transition={{ duration: 0.7, delay, ease: EASE_OUT }}
    >
      {children}
    </Comp>
  );
}

/** Counts from zero to `value` when it first becomes visible. */
export function CountUp({ value, decimals = 0, duration = 1.2 }: { value: number; decimals?: number; duration?: number }) {
  const reduced = useLandingReducedMotion();
  const ref = useRef<HTMLSpanElement>(null);
  const inView = useInView(ref, { once: true, amount: 0.6 });
  const mv = useMotionValue(reduced ? value : 0);
  const text = useTransform(mv, (v) => v.toFixed(decimals));
  useEffect(() => {
    if (reduced) {
      mv.set(value);
      return;
    }
    if (!inView) return;
    const controls = animate(mv, value, { duration, ease: EASE_OUT });
    return () => controls.stop();
  }, [inView, value, reduced, duration, mv]);
  return <motion.span ref={ref} className="count-up">{text}</motion.span>;
}
