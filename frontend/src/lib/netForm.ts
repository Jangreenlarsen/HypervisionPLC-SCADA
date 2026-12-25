// Netværksformularen: hvad maskinen faktisk kører med, og hvad der skal advares om (rene funktioner, så de kan testes)
export interface NicAddr { ip: string; prefix: number | null; dynamic?: boolean }

export interface NetSetup { mode: string; ip: string; prefix: number | null; gateway: string; dns: string[]; hostname: string }
export interface LiveNet { gateway: string; dns: string[]; hostname: string }

const toInt = (ip: string): number => ip.split('.').reduce((n, o) => n * 256 + Number(o), 0);
function inSubnet(ip: string, net: string, prefix: number): boolean {
  const size = 2 ** (32 - prefix);
  return Math.floor(toInt(ip) / size) === Math.floor(toInt(net) / size);
}

/** Det, formularen starter med. Har netkortet kun faste adresser, gælder det, maskinen FAKTISK kører med — også når noget andet er
 *  gemt; ellers kunne en ren DNS-ændring uset skifte adresse, fjerne gatewayen eller gå over på DHCP og tage maskinen af nettet.
 *  Undtagelse: den faste adresse er den gemte reserve-/sekundæradresse fra en DHCP-tilstand (DHCP svarer blot ikke lige nu). */
export function startSetup(saved: Partial<NetSetup> | null, addrs: NicAddr[], live: LiveNet): NetSetup {
  const first = addrs[0];
  const reserve = (saved?.mode === 'dhcp_static' || saved?.mode === 'dhcp_fallback') && addrs.some((a) => a.ip === saved.ip);
  if (first && addrs.every((a) => a.dynamic === false) && !reserve) {
    const prefix = first.prefix ?? 24;
    // Standardruten kan høre til et andet netkort, og 127.x er systemets egen DNS-formidler (systemd-resolved): begge er ubrugelige her
    const dns = live.dns.filter((d) => !d.startsWith('127.'));
    return { mode: 'static', ip: first.ip, prefix, gateway: live.gateway && inSubnet(live.gateway, first.ip, prefix) ? live.gateway : '',
      dns: dns.length ? dns : (saved?.dns ?? []), hostname: live.hostname };
  }
  return { mode: saved?.mode ?? 'dhcp', ip: saved?.ip || first?.ip || '', prefix: saved?.prefix || first?.prefix || 24,
    gateway: saved?.gateway ?? live.gateway, dns: saved?.dns ?? live.dns, hostname: saved?.hostname || live.hostname };
}

/** Ændres kun DNS eller værtsnavn? Så røres netkortet ikke (ifupdown), og der er intet at bekræfte. */
export function onlyDns(backend: string | undefined, mode: string, ip: string, prefix: number, gateway: string, addrs: NicAddr[], liveGateway: string, dns: string[]): boolean {
  return backend === 'ifupdown' && mode === 'static' && dns.length > 0 && addrs.length === 1 && addrs[0].dynamic === false
    && addrs[0].ip === ip.trim() && addrs[0].prefix === Number(prefix) && gateway.trim() === liveGateway;
}

/** Kan DNS angives? Med DHCP på ifupdown kommer DNS altid fra DHCP-serveren. */
export function dnsEditable(backend: string | undefined, mode: string): boolean {
  return mode === 'static' || backend !== 'ifupdown';
}
