import { describe, expect, it } from 'vitest';
import { dnsEditable, onlyDns, startSetup } from './netForm';

const fast = [{ ip: '192.0.2.50', prefix: 24, dynamic: false }];
const lease = [{ ip: '192.0.2.77', prefix: 24, dynamic: true }];

describe('netForm', () => {
  const live = { gateway: '192.0.2.1', dns: ['192.0.2.1'], hostname: 'scada' };
  const saved = { mode: 'dhcp', ip: '', prefix: 0, gateway: '', dns: [], hostname: '' };
  it('starter med det, en maskine med fast IP faktisk kører med — uanset hvad der er gemt', () => {
    const want = { mode: 'static', ip: '192.0.2.50', prefix: 24, ...live };
    expect(startSetup(null, fast, live)).toEqual(want);
    expect(startSetup(saved, fast, live)).toEqual(want);
    expect(startSetup({ ...saved, mode: 'static', ip: '192.0.2.99', prefix: 25 }, fast, live)).toEqual(want);
  });
  it('foreslår hverken et andet netkorts gateway eller systemets lokale DNS-formidler', () => {
    const s = startSetup({ ...saved, dns: ['192.0.2.8'] }, fast, { gateway: '198.51.100.1', dns: ['127.0.0.53'], hostname: 'scada' });
    expect(s.gateway).toBe('');
    expect(s.dns).toEqual(['192.0.2.8']);
  });
  it('en aktiv reserve-IP er ikke fast IP', () => {
    for (const mode of ['dhcp_fallback', 'dhcp_static']) {
      expect(startSetup({ ...saved, mode, ip: '192.0.2.50', prefix: 24 }, fast, live).mode).toBe(mode);
      expect(startSetup({ ...saved, mode, ip: '192.0.2.60', prefix: 24 }, fast, live).mode).toBe('static');
    }
  });
  it('beholder det gemte, når adressen er en lease, ukendt eller mangler', () => {
    expect(startSetup(null, lease, live).mode).toBe('dhcp');
    expect(startSetup({ ...saved, mode: 'dhcp_static', ip: '192.0.2.60' }, [...lease, ...fast], live).mode).toBe('dhcp_static');
    expect(startSetup(null, [], live)).toEqual({ mode: 'dhcp', ip: '', prefix: 24, ...live });
    expect(startSetup(null, [{ ip: '192.0.2.50', prefix: 24 }], live).mode).toBe('dhcp');
  });
  it('kender en ren DNS-ændring', () => {
    expect(onlyDns('ifupdown', 'static', '192.0.2.50', 24, '192.0.2.1', fast, '192.0.2.1', ['192.0.2.1'])).toBe(true);
    expect(onlyDns('ifupdown', 'static', '192.0.2.51', 24, '192.0.2.1', fast, '192.0.2.1', ['192.0.2.1'])).toBe(false);
    expect(onlyDns('ifupdown', 'static', '192.0.2.50', 24, '192.0.2.2', fast, '192.0.2.1', ['192.0.2.1'])).toBe(false);
    expect(onlyDns('ifupdown', 'dhcp', '192.0.2.50', 24, '192.0.2.1', fast, '192.0.2.1', ['192.0.2.1'])).toBe(false);
    expect(onlyDns('ifupdown', 'static', '192.0.2.50', 24, '192.0.2.1', fast, '192.0.2.1', [])).toBe(false);
    expect(onlyDns('nm', 'static', '192.0.2.50', 24, '192.0.2.1', fast, '192.0.2.1', ['192.0.2.1'])).toBe(false);
  });
  it('låser DNS-feltet ved DHCP på ifupdown', () => {
    expect(dnsEditable('ifupdown', 'dhcp')).toBe(false);
    expect(dnsEditable('ifupdown', 'static')).toBe(true);
    expect(dnsEditable('nm', 'dhcp')).toBe(true);
  });
});
