"""Names the console shows for detection events, and how events map to incidents."""

LABEL = {
    'brute_force': 'Brute-force login attempts',
    'password_spray': 'Password spraying',
    'login_after_failures': 'Login succeeded after failures',
    'new_login_location': 'Admin login from a new location',
    'privilege_change': 'User privilege changed',
    'probe_path': 'Probe of sensitive path',
    'scanner': 'Scanner / 404 flood',
    'mass_delete': 'Mass deletion in admin',
    'admin_login_failed': 'Failed admin login',
    'admin_login': 'Admin login',
    'not_found': 'Page not found',
    'admin_delete': 'Admin deleted a record',
}

SOURCE = {
    'admin_login': 'Admin sign-in', 'admin_login_failed': 'Admin sign-in', 'brute_force': 'Admin sign-in',
    'password_spray': 'Admin sign-in', 'login_after_failures': 'Admin sign-in', 'new_login_location': 'Admin sign-in',
    'probe_path': 'Request watch', 'scanner': 'Request watch', 'not_found': 'Request watch',
    'privilege_change': 'User management',
    'admin_delete': 'Admin audit', 'mass_delete': 'Admin audit',
}

SOURCES = [
    ('Admin sign-in', 'Admin portal logins, failures, brute force and new locations'),
    ('Request watch', 'Probes of sensitive paths and 404 floods'),
    ('User management', 'Changes to roles and admin privileges'),
    ('Admin audit', 'Deletions made inside the admin portal'),
]

CRITICAL_TYPES = ('privilege_change', 'mass_delete')


def severity_label(event_type, severity):
    if severity == 'high':
        return 'Critical' if event_type in CRITICAL_TYPES else 'High'
    return {'warning': 'Medium'}.get(severity, 'Low')
