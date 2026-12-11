"""Print every skipped surefire/failsafe test with its reason, grouped reasons, and run/pass totals."""
# Surefire only prints a per-class skip count. List every skipped test with its reason and, when
# JUnit only says "assumption is not true/false", the assume*() condition from the test source.
import glob
import re
import xml.etree.ElementTree as ET

GENERIC = re.compile(r'^(Assumption failed: )?assumption is not (true|false)$|^$')

sources = {}
for path in glob.glob('**/src/test/java/**/*.java', recursive=True) + \
        glob.glob('testsuite*/src/main/java/**/*.java', recursive=True):
    sources.setdefault(path.rsplit('/', 1)[-1][:-5], path)

cache = {}


def read(name):
    if name not in cache:
        path = sources.get(name)
        cache[name] = open(path, encoding='utf-8', errors='replace').read() if path else None
    return cache[name]


def assumes(text):
    return [line.strip().rstrip(';') for line in text.splitlines() if 'assume' in line and '(' in line
            and not re.match(r'\s*(import|public|private|protected|static|void)\b', line)]


def method_bodies(text, method):
    bodies = []
    for match in re.finditer(r'\bvoid\s+' + re.escape(method) + r'\s*\(', text):
        start = text.find('{', match.end())
        if start < 0:
            continue
        depth = 0
        for i in range(start, len(text)):
            if text[i] == '{':
                depth += 1
            elif text[i] == '}':
                depth -= 1
                if depth == 0:
                    bodies.append(text[start:i + 1])
                    break
    return bodies


def explain(classname, method):
    chain = []
    simple = classname.rsplit('.', 1)[-1].split('$')[0]
    while simple and simple not in [c for c, _ in chain]:
        text = read(simple)
        if text is None:
            break
        chain.append((simple, text))
        parent = re.search(r'\bclass\s+' + re.escape(simple) + r'\b[^{]*?\bextends\s+([A-Za-z0-9_]+)', text)
        simple = parent.group(1) if parent else None
    if method:
        for simple, text in chain:
            found = [a for body in method_bodies(text, method) for a in assumes(body)]
            if found:
                return '%s.%s: %s' % (simple, method, '; '.join(dict.fromkeys(found)))
    for simple, text in chain:
        found = assumes(text)
        if found:
            return '%s (class-level): %s' % (simple, '; '.join(list(dict.fromkeys(found))[:4]))
    return None


FRAME = re.compile(r'at io\.netty\.[\w.$]+\((\w+)\.java:(\d+)\)')


def failed_line(trace):
    for simple, line in FRAME.findall(trace or ''):
        text = read(simple)
        if text is not None:
            lines = text.splitlines()
            if int(line) <= len(lines):
                return '%s.java:%s: %s' % (simple, line, lines[int(line) - 1].strip().rstrip(';'))
    return None


# Environment causes behind provider-gated SSL skips (see the "Probe SSL provider native libraries" step).
CAUSES = [
    (r'checkConscryptDisabled|ALPN_CONSCRYPT|Conscrypt',
     'Conscrypt 2.5.2 native lib needs glibc >= 2.14; the upstream CentOS 6 build image ships glibc 2.12,'
     ' so Conscrypt.isAvailable() is false; these classes run in the ssl-providers jobs on ubuntu-latest'),
    (r'checkIfAccpIsDisabled|AmazonCorretto|Accp',
     'ACCP 2.4.1 native lib cannot load on the CentOS 6 glibc 2.12 image (upstream pom notes these tests'
     ' are then skipped); this class runs in the ssl-providers jobs on ubuntu-latest'),
    (r'(ALPN|NPN)_JETTY|JettyAlpnSslEngine|JettyNpnSslEngine',
     'Jetty ALPN/NPN boot-classpath agent is unused: Java 8u252+ has native ALPN and Java 11 never uses Jetty'),
    (r'useDirectBufferNoCleaner|hasDirectBufferNoCleanerConstructor|trySetAccessible',
     'by upstream design on Java 9+: the java11 profile in pom.xml runs tests with --illegal-access=deny and Netty'
     ' keeps io.netty.tryReflectionSetAccessible=false on Java 9+, so the no-cleaner DirectByteBuffer constructor /'
     ' reflective access is intentionally unavailable; the same tests run and pass on the Java 8 legs'),
    (r'Not expected',
     'JdkSslEngineTest wraps SkipTestException: ALPN/NPN provider for this parameter is unavailable on this'
     ' Java version (see the comment above each TestAbortedException in JdkSslEngineTest)'),
]
reports = glob.glob('**/target/surefire-reports/TEST-*.xml', recursive=True)
reports += glob.glob('**/target/failsafe-reports/TEST-*.xml', recursive=True)
run = failed = errored = skipped = 0
groups = {}
for report in sorted(reports):
    for case in ET.parse(report).getroot().iter('testcase'):
        run += 1
        if case.find('failure') is not None:
            failed += 1
        if case.find('error') is not None:
            errored += 1
        skip = case.find('skipped')
        if skip is None:
            continue
        skipped += 1
        reason = ' '.join((skip.get('message') or '').split())
        classname, name = case.get('classname') or '', case.get('name') or ''
        if GENERIC.match(reason):
            at = failed_line(skip.text)
            if at:
                reason = '%s [failed assumption at %s]' % (reason or 'no message', at)
            else:
                method = re.split(r'[{\[(]', name, 1)[0]
                source = explain(classname, None if method == classname else method)
                if source:
                    reason = '%s [failed assumption in %s]' % (reason or 'no message', source)
        elif reason.startswith('assumption was not met'):
            at = failed_line(skip.text)
            if at:
                reason = '%s [failed assumption at %s]' % (reason, at)
        for pattern, cause in CAUSES:
            if re.search(pattern, reason + ' ' + classname):
                reason = '%s [cause: %s]' % (reason or 'no message', cause)
                break
        print('SKIPPED %s.%s -- %s' % (classname, name, reason or 'no reason given'))
        short = re.sub(r'(\[failed assumption (?:at|in) \w+)[^:]*', r'\1', reason or 'no reason given')
        groups.setdefault(short, {}).setdefault(classname.rsplit('.', 1)[-1], 0)
        groups[short][classname.rsplit('.', 1)[-1]] += 1
print('Total skipped tests: %d' % skipped)
# The per-test list above is long; repeat it grouped by reason so every skip reason is visible at once.
print('Skip reasons grouped (count -- reason -- classes):')
for reason, classes in sorted(groups.items(), key=lambda kv: -sum(kv[1].values())):
    print('  %5d -- %s -- %s' % (sum(classes.values()), reason, ', '.join(sorted(classes))))
specs = []
for pom in glob.glob('testsuite-http2/pom.xml'):
    specs = re.findall(r'<excludeSpec>(.*?)</excludeSpec>', open(pom, encoding='utf-8').read())
if specs and glob.glob('testsuite-http2/target'):
    print('h2spec: any "failed" spec in the h2spec report is one of these %d specs upstream lists in'
          ' testsuite-http2/pom.xml <excludeSpecs> as known non-compliances; h2spec-maven-plugin ignores'
          ' them and fails the build on any other failing spec:' % len(specs))
    for spec in specs:
        print('  excluded h2spec: %s' % spec)
print('Test totals over %d report files: run %d, passed %d, failures %d, errors %d, skipped %d'
      % (len(reports), run, run - failed - errored - skipped, failed, errored, skipped))
