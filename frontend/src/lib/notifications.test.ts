import { describe, expect, it } from 'vitest';
import { addStep, buildBody, describeDelay, describeTargets, formFrom, parseRecipients, removeStep, validateForm, type NotifyConfig } from './notifications';

const cfg: NotifyConfig = {
  enabled: true, min_priority: 'high', on_clear: true, batch_s: 20,
  escalation: { enabled: false, default_delay_min: 15, on_clear: false, repeat_min: 0, repeat_max: 3, max_per_hour: 20, steps: [] },
  webhook: { enabled: true, has_url: true, host: 'hooks.example.test', has_token: true },
  email: { enabled: false, host: 'smtp.laces.dk', port: 587, security: 'starttls', username: 'jan', sender: 's@laces.dk', recipients: ['a@b.dk', 'c@d.dk'], has_password: true, provider: 'smtp', has_resend_key: false },
};

describe('notifications', () => {
  it('modtagere: komma, semikolon, mellemrum og linjeskift', () => {
    expect(parseRecipients('a@b.dk, c@d.dk;e@f.dk\ng@h.dk')).toEqual(['a@b.dk', 'c@d.dk', 'e@f.dk', 'g@h.dk']);
    expect(parseRecipients('  \n ')).toEqual([]);
  });
  it('formularen viser aldrig hemmeligheder: adresse, token og adgangskode står tomme', () => {
    const f = formFrom(cfg);
    expect([f.wh_url, f.wh_token, f.em_password]).toEqual(['', '', '']);
    expect(f.em_recipients).toBe('a@b.dk\nc@d.dk');
  });
  it('uændrede hemmeligheder sendes ikke med', () => {
    const body = buildBody(formFrom(cfg)) as any;
    expect(body.webhook).toEqual({ enabled: true });
    expect('password' in body.email).toBe(false);
    expect(body.email.recipients).toEqual(['a@b.dk', 'c@d.dk']);
    expect(body.email.port).toBe(587);
  });
  it('udfyldte hemmeligheder og fjern-valg sendes', () => {
    const f = formFrom(cfg);
    f.wh_url = '  https://x.dk/hook  '; f.wh_token = 'tokentoken123'; f.em_password = 'pw'; f.clear_token = true;
    const body = buildBody(f) as any;
    expect(body.webhook).toEqual({ enabled: true, url: 'https://x.dk/hook', token: 'tokentoken123', clear_token: true });
    expect(body.email.password).toBe('pw');
  });
  it('0 og false er gyldige værdier (batch, til/fra)', () => {
    const f = formFrom({ ...cfg, enabled: false, on_clear: false });
    const body = buildBody(f) as any;
    expect(body.enabled).toBe(false);
    expect(body.on_clear).toBe(false);
  });
  it('Resend: nøglen står tom, udbyderen sendes, og nøglen sendes kun når den er udfyldt', () => {
    const f = formFrom({ ...cfg, email: { ...cfg.email, provider: 'resend', has_resend_key: true } });
    expect(f.em_provider).toBe('resend');
    expect(f.em_resend_key).toBe('');
    let body = buildBody(f) as any;
    expect(body.email.provider).toBe('resend');
    expect('resend_key' in body.email).toBe(false);
    f.em_resend_key = '  re_abcdefghijklmnop1234  ';
    body = buildBody(f) as any;
    expect(body.email.resend_key).toBe('re_abcdefghijklmnop1234');
    f.clear_resend_key = true;
    expect((buildBody(f) as any).email.clear_resend_key).toBe(true);
  });

  it('eskalering: trin oversættes begge veje, tom ventetid = null (tagets svartid), modtagere parses', () => {
    const c: NotifyConfig = { ...cfg, escalation: { ...cfg.escalation, enabled: true, steps: [
      { delay_min: 5, webhook: true, recipients: [] }, { delay_min: null, webhook: false, recipients: ['a@b.dk', 'c@d.dk'] }] } };
    const f = formFrom(c);
    expect(f.esc_steps).toEqual([{ delay: '5', webhook: true, recipients: '' }, { delay: '', webhook: false, recipients: 'a@b.dk\nc@d.dk' }]);
    const body = buildBody(f) as any;
    expect(body.escalation.steps).toEqual(c.escalation.steps);
    expect(body.escalation.enabled).toBe(true);
    expect(JSON.stringify(buildBody(formFrom({ ...c, escalation: body.escalation })))).toBe(JSON.stringify(body));   // rundtur uden ændring
  });
  it('eskalering: ventetiden 0 sendes som 0 (afvises af serveren), ikke som "tagets svartid"', () => {
    const f = formFrom(cfg);
    f.esc_steps = [{ delay: '0', webhook: true, recipients: '' }, { delay: '  ', webhook: true, recipients: '' }];
    const steps = (buildBody(f) as any).escalation.steps;
    expect(steps[0].delay_min).toBe(0);
    expect(steps[1].delay_min).toBeNull();
  });
  it('eskalering: højst tre trin, og et trin kan fjernes', () => {
    let steps = addStep([]);
    steps = addStep(addStep(steps));
    expect(steps).toHaveLength(3);
    expect(addStep(steps)).toHaveLength(3);
    expect(removeStep(steps, 1)).toHaveLength(2);
    expect(steps[0]).toEqual({ delay: '', webhook: true, recipients: '' });
  });
  it('eskalering: beskrivelse af ventetid og modtagere', () => {
    expect(describeDelay({ delay: '5', webhook: true, recipients: '' }, 0, 15)).toBe('5 min efter at alarmen er rejst');
    expect(describeDelay({ delay: '', webhook: true, recipients: '' }, 1, 15)).toBe('tagets svartid (ellers 15 min) efter trin 1');
    expect(describeTargets({ delay: '', webhook: true, recipients: 'a@b.dk, c@d.dk' })).toBe('webhook · 2 e-mailadresser');
    expect(describeTargets({ delay: '', webhook: false, recipients: 'a@b.dk' })).toBe('1 e-mailadresse');
    expect(describeTargets({ delay: '', webhook: false, recipients: ' ' })).toBe('ingen modtager');
  });

  it('validateForm: gyldig formular giver ingen fejl', () => {
    expect(validateForm(formFrom(cfg))).toBeNull();
  });
  it('validateForm: tomme, NaN- og brøk-tal afvises med feltets navn', () => {
    const f = () => formFrom(cfg);
    let x = f(); (x as any).esc_default_delay = ''; expect(validateForm(x)).toMatch(/Standardventetiden/);
    x = f(); (x as any).esc_max_per_hour = 'abc'; expect(validateForm(x)).toMatch(/Loftet/);
    x = f(); (x as any).esc_repeat_max = null; expect(validateForm(x)).toMatch(/gentagelser/);
    x = f(); x.esc_repeat_min = 1.5; expect(validateForm(x)).toMatch(/Gentagelsen/);
    x = f(); x.esc_repeat_min = 0; expect(validateForm(x)).toBeNull();                  // 0 er gyldigt (aldrig gentag)
    x = f(); (x as any).batch_s = ''; expect(validateForm(x)).toMatch(/Samletid/);
    x = f(); x.em_port = 0; expect(validateForm(x)).toMatch(/SMTP-port/);
    x = f(); x.esc_steps = [{ delay: '0', webhook: true, recipients: '' }]; expect(validateForm(x)).toMatch(/trin 1/);
    x = f(); x.esc_steps = [{ delay: 'x', webhook: true, recipients: '' }]; expect(validateForm(x)).toMatch(/trin 1/);
    x = f(); x.esc_steps = [{ delay: '', webhook: true, recipients: '' }, { delay: '30', webhook: true, recipients: '' }]; expect(validateForm(x)).toBeNull();
  });
});
