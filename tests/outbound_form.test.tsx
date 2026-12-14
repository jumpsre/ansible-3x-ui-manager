import { useState } from 'react';
import { fireEvent, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import Modal from '@/pages/xray/outbounds/OutboundFormModal';
import { renderWithProviders } from '../test-utils';
import fixture from './fixture.json';

it('shows ForceIPv4 and retains the policy when the outbound is confirmed untouched', async () => {
  const confirm = vi.fn();
  function Editor() {
    const [open, setOpen] = useState(false);
    return <>
      <button onClick={() => setOpen(true)}>Edit direct</button>
      <Modal open={open} outbound={open ? fixture.outbound : null} existingTags={[]}
        onClose={() => setOpen(false)} onConfirm={confirm} />
    </>;
  }

  const view = renderWithProviders(<Editor />);
  fireEvent.click(view.getByText('Edit direct'));
  await waitFor(() => {
    const field = document.querySelector('label[title="Strategy"]')?.closest('.ant-form-item');
    const select = field?.querySelector('select');
    const value = select?.selectedOptions[0]?.text ??
      field?.querySelector('.ant-select-selection-item,.ant-select-content')?.textContent;
    expect(value).toBe('ForceIPv4');
  });
  fireEvent.click(document.querySelector('.ant-modal-footer .ant-btn-primary')!);
  await waitFor(() => expect(confirm).toHaveBeenCalledOnce());
  const [saved] = confirm.mock.calls[0];
  expect(saved.settings.domainStrategy).toBe(fixture.panel === '3.4.2' ? 'ForceIPv4' : undefined);
  expect(saved.settings.targetStrategy).toBeUndefined();
  expect(saved.targetStrategy).toBeUndefined();
  expect(saved.streamSettings.sockopt.domainStrategy).toBe('ForceIPv4');
  expect(saved.settings.finalRules[0]).toEqual({ action: 'block', ip: ['::/0'] });
});
