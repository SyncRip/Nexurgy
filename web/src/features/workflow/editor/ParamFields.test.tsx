// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { WorkflowNodeType } from '../../../api/types';
import { I18nProvider } from '../../../i18n/I18nProvider';
import { NodeInspector } from './Inspector';
import type { FieldEnv } from './ParamFields';

const lookups: FieldEnv['lookups'] = {
  files: [], filesError: null, reloadFiles: vi.fn(), modelConfigs: [], modelConfigsError: null,
  fileVersion: () => undefined, modelConfig: () => undefined,
};
const node = (properties: Record<string, unknown>, type = 'assembly_from_spec'): WorkflowNodeType => ({
  type, category: 'engineering', inputs: [], outputs: [], params_schema: { properties },
  max_attempts: 1, uses_ai: false, doc: '',
});

function Fields({ def, initial = {}, readOnly = false, changed }: {
  def: WorkflowNodeType; initial?: Record<string, unknown>; readOnly?: boolean;
  changed: (name: string, value: unknown) => void;
}) {
  const [params, setParams] = useState(initial);
  return <NodeInspector nodeId="n1" def={def} label={null} params={params} errors={[]}
    env={{ projectId: 'p1', nodeType: def.type, readOnly, lookups, connectedInputs: new Set() }}
    onParam={(name, value) => { changed(name, value); setParams((p) => ({ ...p, [name]: value })); }}
    onLabel={vi.fn()} onDelete={vi.fn()} />;
}

beforeEach(() => localStorage.setItem('partroute.lang', 'en'));

describe('workflow typed parameter controls', () => {
  it('shows true/false defaults and persists checkbox changes as booleans', () => {
    const changed = vi.fn();
    render(<I18nProvider><Fields changed={changed} def={node({
      run_checks: { type: 'boolean', default: true },
      reuse_earlier_builds: { type: 'boolean', default: false },
    })} /></I18nProvider>);
    const checks = screen.getByRole('checkbox', { name: 'Run the assembly checks' });
    const reuse = screen.getByRole('checkbox', { name: 'Reuse parts built in earlier runs' });
    expect(checks).toHaveProperty('checked', true);
    expect(reuse).toHaveProperty('checked', false);
    fireEvent.click(checks);
    expect(changed).toHaveBeenLastCalledWith('run_checks', false);
    fireEvent.click(reuse);
    expect(changed).toHaveBeenLastCalledWith('reuse_earlier_builds', true);
    fireEvent.click(reuse);
    expect(changed).toHaveBeenLastCalledWith('reuse_earlier_builds', false);
    expect(reuse.getAttribute('aria-describedby')).toBeTruthy();
  });

  it.each([
    ['false', false], ['true', true], [false, false], [true, true],
    [0, false], [1, true], ['0', false], ['1', true],
    ['on', true], ['off', false], ['t', true], ['f', false],
    ['yes', true], ['no', false], ['y', true], ['n', false],
    ['TRUE', true], ['OFF', false],
  ] as const)(
    'displays saved %s without converting a false value to truthy', (saved, checked) => {
      const changed = vi.fn();
      render(<I18nProvider><Fields changed={changed} initial={{ reuse_earlier_builds: saved }}
        def={node({ reuse_earlier_builds: { type: 'boolean', default: true } })} /></I18nProvider>);
      const input = screen.getByRole('checkbox', { name: 'Reuse parts built in earlier runs' });
      expect(input).toHaveProperty('checked', checked);
      expect(changed).not.toHaveBeenCalled();
      fireEvent.click(input);
      expect(changed).toHaveBeenLastCalledWith('reuse_earlier_builds', !checked);
    },
  );

  it('offers the request / project setting for the nullable model_3d CAD tool params and clears back to it', () => {
    const changed = vi.fn();
    render(<I18nProvider><Fields changed={changed} def={node({
      preferred_tool: { anyOf: [{ enum: ['auto', 'cadquery', 'build123d', 'ocp', 'simplecadapi'], type: 'string' }, { type: 'null' }], default: null },
      allowed_tools: { anyOf: [{ type: 'array', items: { enum: ['cadquery', 'build123d', 'ocp', 'simplecadapi'], type: 'string' }, minItems: 1 }, { type: 'null' }], default: null },
    }, 'model_3d')} /></I18nProvider>);
    const preferred = screen.getByRole('combobox', { name: 'Preferred CAD tool' });
    expect(preferred).toHaveProperty('value', '');
    fireEvent.change(preferred, { target: { value: 'ocp' } });
    expect(changed).toHaveBeenLastCalledWith('preferred_tool', 'ocp');
    fireEvent.change(preferred, { target: { value: '' } });
    expect(changed).toHaveBeenLastCalledWith('preferred_tool', null);
    const ocp = screen.getByRole('button', { name: 'OCP 7.9' });
    fireEvent.click(ocp);
    expect(changed).toHaveBeenLastCalledWith('allowed_tools', ['ocp']);
    fireEvent.click(ocp);
    expect(changed).toHaveBeenLastCalledWith('allowed_tools', null);
    expect(screen.queryByText('Pick at least one.')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'SimpleCADAPI 2.2' }));
    expect(changed).toHaveBeenLastCalledWith('allowed_tools', ['simplecadapi']);
  });

  it('keeps a read-only boolean disabled', () => {
    render(<I18nProvider><Fields changed={vi.fn()} readOnly def={node({ run_checks: { type: 'boolean', default: true } })} /></I18nProvider>);
    expect(screen.getByRole('checkbox', { name: 'Run the assembly checks' })).toHaveProperty('disabled', true);
  });

  it('edits a nullable bounded integer as a number and clears it to null', () => {
    const changed = vi.fn();
    render(<I18nProvider><Fields changed={changed} def={node({ modeling_concurrency: {
      anyOf: [{ type: 'integer', minimum: 1, maximum: 8 }, { type: 'null' }], default: null,
    } })} /></I18nProvider>);
    const input = screen.getByRole('spinbutton', { name: 'Parts modeled at the same time' });
    expect([input.getAttribute('min'), input.getAttribute('max'), input.getAttribute('step')]).toEqual(['1', '8', '1']);
    expect(input.getAttribute('aria-invalid')).toBeNull();
    fireEvent.change(input, { target: { value: '3' } });
    expect(changed).toHaveBeenLastCalledWith('modeling_concurrency', 3);
    changed.mockClear();
    for (const value of ['0', '9', '1.5']) {
      fireEvent.change(input, { target: { value } });
      expect(input.getAttribute('aria-invalid')).toBe('true');
      expect(changed).not.toHaveBeenCalled();
    }
    fireEvent.change(input, { target: { value: '' } });
    expect(changed).toHaveBeenLastCalledWith('modeling_concurrency', null);
    expect(input.getAttribute('aria-invalid')).toBeNull();
  });

  it('retains valid zero but never turns an empty required number into zero', () => {
    const changed = vi.fn();
    render(<I18nProvider><Fields changed={changed} def={node({ clearance: { type: 'number', minimum: 0, default: 1 } })} /></I18nProvider>);
    const input = screen.getByRole('spinbutton', { name: 'Clearance' });
    fireEvent.change(input, { target: { value: '0' } });
    expect(changed).toHaveBeenLastCalledWith('clearance', 0);
    changed.mockClear();
    fireEvent.change(input, { target: { value: '' } });
    expect(changed).not.toHaveBeenCalled();
    expect(input.getAttribute('aria-invalid')).toBe('true');
  });

  it('does not erase a nullable number when the browser reports invalid partial input', () => {
    const changed = vi.fn();
    render(<I18nProvider><Fields changed={changed} def={node({ modeling_concurrency: {
      anyOf: [{ type: 'integer', minimum: 1 }, { type: 'null' }], default: 3,
    } })} /></I18nProvider>);
    const input = screen.getByRole('spinbutton', { name: 'Parts modeled at the same time' }) as HTMLInputElement;
    // Browsers expose an incomplete number such as '-' as empty with badInput=true.
    Object.defineProperty(input.validity, 'badInput', { configurable: true, value: true });
    fireEvent.change(input, { target: { value: '' } });
    expect(changed).not.toHaveBeenCalled();
    expect(input.getAttribute('aria-invalid')).toBe('true');
  });

  it('shows the new-design opt-in and its authorization/assumption explanation', () => {
    localStorage.setItem('partroute.lang', 'zh');
    render(<I18nProvider><Fields changed={vi.fn()} def={node({ design_from_requirements: { type: 'boolean', default: false } }, 'engineering_spec')} /></I18nProvider>);
    const input = screen.getByRole('checkbox', { name: '设计补全尺寸与装配定位' });
    expect(input).toHaveProperty('checked', false);
    expect(document.getElementById(input.getAttribute('aria-describedby')!)?.textContent).toContain('原始资料中的事实仍保留');
  });
});
