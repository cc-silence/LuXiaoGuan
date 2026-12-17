"""Bounded, privacy-safe SSH return-path evidence."""

import re

def summarize_link_probe(text):
    from .management_link import _sections
    if not isinstance(text, str) or len(text.encode('utf-8')) > 256 * 1024:
        return dict(link_report_valid=False)
    parts = _sections(text)
    result = dict(link_report_valid={'route','neigh','fdb','brctl','interfaces','end'} <= parts.keys())
    for section in ('route', 'neigh', 'fdb', 'brctl', 'interfaces'):
        result['link_' + section + '_rows'] = min(4096, sum(bool(line) for line in parts.get(section, ())))
    neighbors = [line.split() for line in parts.get('neigh', ())]
    result['link_neighbor_usable'] = sum('lladdr' in row and not {'FAILED','INCOMPLETE'} & set(row) for row in neighbors)
    macs = set()
    for row in neighbors:
        if 'lladdr' in row and not {'FAILED','INCOMPLETE'} & set(row):
            pos = row.index('lladdr') + 1
            if pos < len(row):
                macs.add(row[pos].lower())
    result['link_neighbor_mac_count'] = len(macs)
    result['link_fdb_peer_rows'] = sum(bool(row) and row[0].lower() in macs and 'dev' in row and 'self' not in row
        for row in (line.split() for line in parts.get('fdb', ())))
    result['link_brctl_peer_rows'] = sum(len(row)>=3 and row[1].lower() in macs and row[2].lower()=='no'
        for row in (line.split() for line in parts.get('brctl', ())))
    links = [line.split('|') for line in parts.get('interfaces', ())]
    result['link_bridge_count'] = sum(len(row)==6 and row[3]=='bridge' for row in links)
    result['link_port_count'] = sum(len(row)==6 and bool(row[4]) for row in links)
    result['link_lower_count'] = sum(len(row[5].split()) for row in links if len(row)==6)
    tools = dict(line.split('=', 1) for line in parts.get('tools', ()) if '=' in line)
    for tool in ('ip', 'bridge', 'brctl'):
        result['link_' + tool + '_available'] = (int(tools[tool]) if tools.get(tool) in ('0', '1') else None)
    return result


SECTIONS = ('route', 'neigh', 'fdb', 'brctl', 'tools', 'interfaces')
REASONS = frozenset({'unverified', 'invalid_report', 'incomplete_report', 'ambiguous_route',
    'invalid_route', 'invalid_interfaces', 'unresolved_interface', 'invalid_phy',
    'unresolved_bridge', 'unsupported_link', 'topology_depth', 'probe_failed'})
ERRORS = frozenset({'not_found', 'unsupported', 'permission', 'no_device', 'other'})
STATES = frozenset({'REACHABLE', 'STALE', 'DELAY', 'PROBE', 'FAILED', 'INCOMPLETE',
                    'PERMANENT', 'NOARP', 'NONE', 'unknown'})
INT_FIELDS = frozenset({'exit_code', 'columns', 'mac_column', 'port_number', 'type_number',
                        'phy_number', 'vlan', 'family', 'rows', 'malformed_rows', 'omitted_rows'})
BOOL_FIELDS = frozenset({'peer', 'has_mac', 'has_via', 'dev_present', 'local', 'master',
                         'available', 'help_showmacs', 'help_present'})


def _number(value, base=10):
    try:
        number = int(value, base)
    except (TypeError, ValueError):
        return None
    return number if 0 <= number <= 65535 else None


def _field(tokens, key):
    try:
        return tokens[tokens.index(key) + 1]
    except (ValueError, IndexError):
        return ''


def _error(lines):
    text = '\n'.join(lines).lower()
    for phrases, code in ((('not found', 'not installed'), 'not_found'),
                          (('permission denied', 'operation not permitted'), 'permission'),
                          (('no such device', 'does not exist', 'cannot find device'), 'no_device'),
                          (('unknown command', 'invalid argument', 'usage:', 'not supported',
                            'unrecognized', 'invalid option'), 'unsupported')):
        if any(phrase in text for phrase in phrases):
            return code
    return 'other'


def detail_link_probe(text, *, phase='initial', reason='unverified'):
    """Project selected fields to a closed schema; never retain arbitrary text."""
    from .management_link import _sections
    import ipaddress
    result = dict(schema=1, valid=False, phase=phase, reason=reason, sections={})
    if not isinstance(text, str) or len(text.encode('utf-8')) > 256 * 1024:
        return sanitize_link_probe_detail(result)
    parts = _sections(text)
    result['valid'] = {'route', 'neigh', 'fdb', 'brctl', 'interfaces', 'end'} <= parts.keys()
    sections = result['sections']
    interfaces = {}

    def ref(name):
        if not name:
            return ''
        if name not in interfaces and len(interfaces) < 512:
            interfaces[name] = 'if' + str(len(interfaces) + 1)
        return interfaces.get(name, '')

    def address(value):
        try:
            return ipaddress.ip_address(value.split('%', 1)[0])
        except ValueError:
            return None

    def meta(name, exit_key):
        lines = [line for line in parts.get(name, ()) if line]
        row = {'rows': min(len(lines), 65535)}
        codes = [line.split('=', 1)[1] for line in lines if line.startswith(exit_key + '=')]
        if codes:
            row['exit_code'] = _number(codes[-1])
            if row['exit_code'] not in (None, 0):
                row['error'] = _error(lines)
        return row

    interface_rows = []
    malformed = 0
    for line in parts.get('interfaces', ())[:256]:
        row = line.split('|')
        if len(row) != 6:
            malformed += 1
            continue
        name, phy, type_number, kind, port, lower = row
        interface_rows.append(dict(if_ref=ref(name), kind=kind,
            phy_number=_number(phy[3:]) if re.fullmatch(r'phy[0-9]+', phy) else None,
            type_number=_number(type_number), port_number=_number(port, 0) if port else None,
            lower_refs=[ref(value) for value in lower.split()[:64]]))
    sections['interfaces'] = [dict(rows=len(parts.get('interfaces', ())), malformed_rows=malformed)] + interface_rows

    route_rows = [line.split() for line in parts.get('route', ()) if 'dev' in line.split()]
    next_hop = None
    sections['route'] = [meta('route', 'route_exit')]
    for row in route_rows[:32]:
        hop = address(_field(row, 'via') or row[0])
        if len(route_rows) == 1:
            next_hop = hop
        sections['route'].append(dict(if_ref=ref(_field(row, 'dev')), has_via='via' in row,
                                      family=hop.version if hop else None, columns=len(row)))
    macs = set()
    sections['neigh'] = []
    for line in parts.get('neigh', ())[:256]:
        row = line.split()
        if not row or next_hop is None or address(row[0]) != next_hop:
            continue
        mac = _field(row, 'lladdr').lower()
        valid_mac = bool(re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', mac))
        if valid_mac and not {'FAILED', 'INCOMPLETE'} & set(row):
            macs.add(mac)
        sections['neigh'].append(dict(peer=True, if_ref=ref(_field(row, 'dev')),
            has_mac=valid_mac, state=next((token for token in row if token in STATES), 'unknown'),
            columns=len(row)))
    for name, exit_key in (('fdb', 'bridge_fdb_exit'), ('brctl', 'brctl_showmacs_exit')):
        sections[name] = [meta(name, exit_key)]
        for line in parts.get(name, ()):
            row = line.split()
            matches = [i for i, token in enumerate(row) if token.lower() in macs]
            if not matches:
                continue
            detail = dict(peer=True, columns=len(row), mac_column=matches[0])
            if name == 'fdb':
                detail.update(if_ref=ref(_field(row, 'dev')), dev_present='dev' in row,
                              local='self' in row, master='master' in row,
                              vlan=_number(_field(row, 'vlan')))
            else:
                detail.update(port_number=_number(row[0]),
                              local=(len(row) > 2 and row[2].lower() == 'yes'))
            sections[name].append(detail)
            if len(sections[name]) >= 64:
                break
    tools = dict(line.split('=', 1) for line in parts.get('tools', ()) if '=' in line)
    sections['tools'] = [dict(command=tool, available=tools.get(tool) == '1')
                         for tool in ('ip', 'bridge', 'brctl') if tools.get(tool) in ('0', '1')]
    neighbor_meta = meta('neigh', 'neighbor_exit')
    if 'exit_code' in neighbor_meta:
        sections['tools'].append(dict(command='ip_neigh', exit_code=neighbor_meta['exit_code'],
            error=neighbor_meta.get('error', 'other')))
    help_lines = parts.get('help', ())
    if 'help' in parts:
        sections['tools'].append(dict(command='brctl_help', help_present=bool(help_lines),
            help_showmacs=any(re.search(r'\bshowmacs\b', line) for line in help_lines),
            **meta('help', 'brctl_help_exit')))
    return sanitize_link_probe_detail(result)


def sanitize_link_probe_detail(value):
    """Validate and bound already-redacted probe details at ZIP export."""
    if not isinstance(value, dict) or value.get('schema') != 1 or type(value.get('valid')) is not bool:
        return {"schema": 1, "valid": False, "sections": {}}
    sections = value.get('sections')
    if not isinstance(sections, dict):
        return {"schema": 1, "valid": False, "sections": {}}
    result = {}
    for name in SECTIONS:
        rows = sections.get(name, [])
        if not isinstance(rows, list):
            rows = []
        clean_rows = []
        for row in rows[:64]:
            if not isinstance(row, dict):
                continue
            clean = {}
            allowed_ints = {
                'route': {'exit_code', 'columns', 'family', 'rows'},
                'neigh': {'exit_code'},
                'fdb': {'exit_code', 'columns', 'mac_column', 'port_number', 'vlan', 'rows'},
                'brctl': {'exit_code', 'columns', 'mac_column', 'port_number', 'rows'},
                'tools': {'exit_code', 'rows'},
                'interfaces': {'rows', 'malformed_rows', 'phy_number', 'type_number', 'port_number'},
            }[name]
            for key in INT_FIELDS & allowed_ints:
                number = row.get(key)
                if type(number) is int and 0 <= number <= 65535:
                    clean[key] = number
            allowed_bools = {
                'route': {'has_via'}, 'neigh': {'peer', 'has_mac'},
                'fdb': {'peer', 'dev_present', 'local', 'master'},
                'brctl': {'peer', 'local'},
                'tools': {'available', 'help_showmacs', 'help_present'},
                'interfaces': set(),
            }[name]
            for key in BOOL_FIELDS & allowed_bools:
                if type(row.get(key)) is bool:
                    clean[key] = row[key]
            allowed_tokens = {
                'route': {'error': ERRORS}, 'neigh': {'state': STATES, 'error': ERRORS},
                'fdb': {'error': ERRORS}, 'brctl': {'error': ERRORS},
                'tools': {'error': ERRORS, 'command': {'ip', 'bridge', 'brctl', 'brctl_help', 'ip_neigh'}},
                'interfaces': {'kind': {'bridge', 'link'}},
            }[name]
            for key, allowed in allowed_tokens.items():
                token = row.get(key)
                if isinstance(token, str) and token in allowed:
                    clean[key] = token
            if name in {'route', 'neigh', 'fdb', 'interfaces'}:
                token = row.get('if_ref')
                if isinstance(token, str) and re.fullmatch(r'if[1-9][0-9]{0,2}', token):
                    clean['if_ref'] = token
            if name == 'interfaces':
                refs = row.get('lower_refs')
                if isinstance(refs, list):
                    clean['lower_refs'] = [token for token in refs[:64] if isinstance(token, str)
                                           and re.fullmatch(r'if[1-9][0-9]{0,2}', token)]
            if clean:
                clean_rows.append(clean)
        result[name] = clean_rows
    phase = value.get('phase')
    reason = value.get('reason')
    return dict(schema=1, valid=value['valid'], sections=result,
                phase=phase if isinstance(phase, str) and phase in {'initial', 'followup'} else 'initial',
                reason=reason if isinstance(reason, str) and reason in REASONS else 'unverified')
