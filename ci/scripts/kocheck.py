#!/usr/bin/env python3
"""kocheck: offline modversion/symbol resolver for GKI vendor modules (prototype).
usage: kocheck.py --symvers FILE [--symvers FILE2 ...] --mods DIR [DIR...] [--json out]
Pure stdlib. Parses ELF64-LE .ko: .modinfo, __versions, .symtab (undef + __ksymtab_/__crc_ exports), signature trailer."""
import sys, os, struct, hashlib, json, argparse

SIG_MAGIC = b"~Module signature appended~\n"

def parse_ko(path):
    d = open(path, 'rb').read()
    r = {'path': path, 'size': len(d), 'sha256': hashlib.sha256(d).hexdigest()}
    r['signed'] = d.endswith(SIG_MAGIC)
    if r['signed']:
        # struct module_signature (12 bytes) precedes magic; sig_len is big-endian u32 at the end
        siglen = struct.unpack('>I', d[-len(SIG_MAGIC)-4:-len(SIG_MAGIC)])[0]
        r['siglen'] = siglen
        d = d[:-(len(SIG_MAGIC) + 12 + siglen)]
    assert d[:4] == b'\x7fELF' and d[4] == 2 and d[5] == 1, 'not ELF64LE'
    shoff = struct.unpack_from('<Q', d, 0x28)[0]
    shentsize, shnum, shstrndx = struct.unpack_from('<HHH', d, 0x3A)
    secs = []
    for i in range(shnum):
        nm, ty, fl, ad, off, sz, lk, inf, al, es = struct.unpack_from('<IIQQQQIIQQ', d, shoff + i*shentsize)
        secs.append(dict(nm=nm, ty=ty, off=off, sz=sz, lk=lk, es=es))
    stroff = secs[shstrndx]['off']
    def cstr(o):
        e = d.index(b'\0', o); return d[o:e].decode('latin1')
    for s in secs: s['name'] = cstr(stroff + s['nm'])
    by = {s['name']: s for s in secs}
    # modinfo
    mi = {}
    if '.modinfo' in by:
        s = by['.modinfo']
        for kv in d[s['off']:s['off']+s['sz']].split(b'\0'):
            if b'=' in kv:
                k, v = kv.split(b'=', 1); mi.setdefault(k.decode(), []).append(v.decode('latin1'))
    r['vermagic'] = (mi.get('vermagic') or [''])[0]
    r['name'] = (mi.get('name') or [os.path.basename(path)[:-3]])[0]
    r['depends'] = [x for x in (mi.get('depends') or [''])[0].split(',') if x]
    r['softdep'] = mi.get('softdep', [])
    r['intree'] = 'intree' in mi
    r['license'] = (mi.get('license') or [''])[0]
    r['scmversion'] = (mi.get('scmversion') or [''])[0]
    # __versions
    ver = {}
    if '__versions' in by:
        s = by['__versions']
        for o in range(s['off'], s['off'] + s['sz'], 64):
            crc = struct.unpack_from('<Q', d, o)[0]
            nm = d[o+8:o+64].split(b'\0')[0].decode('latin1')
            ver[nm] = crc & 0xffffffff
    r['versions'] = ver
    # symtab
    undef, exports = set(), {}
    if '.symtab' in by:
        st = by['.symtab']; strs = secs[st['lk']]['off']
        for o in range(st['off'], st['off'] + st['sz'], 24):
            n, info, oth, shndx, val, sz = struct.unpack_from('<IBBHQQ', d, o)
            if not n: continue
            nm = cstr(strs + n)
            if shndx == 0:
                undef.add(nm)
            elif nm.startswith('__crc_'):
                if shndx == 0xfff1: c = val & 0xffffffff
                else: c = struct.unpack_from('<I', d, secs[shndx]['off'] + val)[0]
                exports.setdefault(nm[6:], {})['crc'] = c
            elif nm.startswith('__ksymtab_') and nm != '__ksymtab_strings':
                exports.setdefault(nm[10:], {})['ks'] = True
    r['undef'] = sorted(undef)
    r['exports'] = {k: v.get('crc') for k, v in exports.items() if 'crc' in v}
    r['has_symtab'] = '.symtab' in by
    return r

def load_symvers(files):
    tab = {}
    for f in files:
        for line in open(f):
            p = line.rstrip('\n').split('\t')
            if len(p) < 4: continue
            tab[p[1]] = dict(crc=int(p[0], 16), mod=p[2], kind=p[3], ns=p[4] if len(p) > 4 else '')
    return tab

def find_kos(dirs):
    out = []
    for d in dirs:
        for dp, _, fs in os.walk(d):
            out += [os.path.join(dp, f) for f in fs if f.endswith('.ko')]
    return sorted(out)

def check(mods, sv, modexp):
    """modexp: symbol -> (crc, modname) from the module set itself (inter-module)."""
    res = {}
    for m in mods:
        bad = []; from_kernel = 0; from_mod = {}; 
        for s, crc in m['versions'].items():
            if s in sv:
                if sv[s]['crc'] == crc: from_kernel += 1
                else: bad.append(('CRC_MISMATCH', s, crc, sv[s]['crc']))
            elif s in modexp:
                if modexp[s][0] == crc: from_mod.setdefault(modexp[s][1], []).append(s)
                else: bad.append(('CRC_MISMATCH_MOD', s, crc, modexp[s][0]))
            else:
                bad.append(('MISSING', s, crc, None))
        unver = [s for s in m['undef'] if s not in m['versions'] and s not in sv and s not in modexp]
        res[m['path']] = dict(kernel=from_kernel, intermod={k: len(v) for k, v in from_mod.items()},
                              bad=bad, unversioned_unresolved=unver)
    return res

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--symvers', action='append', required=True)
    ap.add_argument('--mods', nargs='+', required=True)
    ap.add_argument('--json'); ap.add_argument('--parsed')
    a = ap.parse_args()
    sv = load_symvers(a.symvers)
    mods = [parse_ko(p) for p in find_kos(a.mods)]
    modexp = {}
    for m in mods:
        for s, c in m['exports'].items(): modexp[s] = (c, m['name'])
    res = check(mods, sv, modexp)
    nb = sum(1 for v in res.values() if v['bad'])
    tot = sum(len(m['versions']) for m in mods)
    print(f"modules={len(mods)} versioned_symbol_refs={tot} modules_with_failures={nb}")
    for p, v in res.items():
        if v['bad']:
            print('FAIL', p, [(b[0], b[1]) for b in v['bad']][:5], '... total', len(v['bad']))
    if a.json: json.dump(res, open(a.json, 'w'), indent=1, default=str)
    if a.parsed: json.dump(mods, open(a.parsed, 'w'), default=str)
    sys.exit(1 if nb else 0)
