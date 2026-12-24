#!/usr/bin/env python3
"""Summarize the surefire/failsafe XML reports of a build: totals per module, then every
skipped test grouped by its skip reason, so the test count and skip reasons are the last
lines of the job log.

JUnit assumptions raised without a message (`assumeTrue(cond)`) leave no reason in the XML
report, so for those the reason is read from the test source: the `assume*`/`@Disabled`/
`@Enabled*` guard in the skipped method (walking up its superclasses), or in the class's
`@BeforeEach`/`@BeforeAll` setup."""
import collections
import glob
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

root = sys.argv[1] if len(sys.argv) > 1 else "."
build_output = sys.argv[2] if len(sys.argv) > 2 else os.path.join(root, "build.output")
reports = sorted(
    glob.glob(os.path.join(root, "**/target/surefire-reports/TEST-*.xml"), recursive=True)
    + glob.glob(os.path.join(root, "**/target/failsafe-reports/TEST-*.xml"), recursive=True)
)

JAVA_FILES = collections.defaultdict(list)
try:
    listed = subprocess.run(["git", "-C", root, "ls-files", "*.java"], capture_output=True,
                            text=True, check=True).stdout.split()
except (OSError, subprocess.CalledProcessError):
    listed = []
for path in listed:
    JAVA_FILES[os.path.basename(path)[:-5]].append(os.path.join(root, path))

ASSUME = re.compile(r"(assume\w*\s*\(.*|new TestAbortedException\(.*)")
ANNOTATION = re.compile(r"^\s*(@(Disabled|Enabled)\w*.*)")
_source_cache = {}


def source(path):
    if path not in _source_cache:
        with open(path, encoding="utf-8", errors="replace") as fh:
            _source_cache[path] = fh.read().splitlines()
    return _source_cache[path]


def class_files(simple, module):
    paths = JAVA_FILES.get(simple, [])
    return sorted(paths, key=lambda p: 0 if os.path.relpath(p, root).startswith(module + os.sep) else 1)


KEYWORDS = {"if", "for", "while", "switch", "catch", "synchronized", "return", "new", "super", "this"}


def definitions(lines, name):
    """Indexes of the lines defining method `name`, every overload (not calls, not abstract declarations)."""
    sig = re.compile(r"^\s*(@\w+\s+)*([\w<>\[\],?]+\s+)+" + re.escape(name) + r"\s*\([^;]*$")
    return [i for i, line in enumerate(lines)
            if sig.search(line) and not line.strip().startswith(("return", "new ", "//", "*"))]


def definition(lines, name):
    found = definitions(lines, name)
    return found[0] if found else None


def body(lines, i):
    out, depth, started = [], 0, False
    for line in lines[i:i + 600]:
        out.append(line)
        depth += line.count("{") - line.count("}")
        started = started or "{" in line
        if started and depth <= 0:
            break
    return out


def assumes(block):
    return [m.group(1).strip() for m in map(ASSUME.search, block) if m]


def class_chain(module, classname):
    chain, simple, seen = [], classname.split(".")[-1].split("$")[0], set()
    while simple and simple not in seen and len(chain) < 10:
        seen.add(simple)
        files = class_files(simple, module)
        if not files:
            break
        lines = source(files[0])
        chain.append(lines)
        ext = re.search(r"\bextends\s+(\w+)", "\n".join(lines))
        simple = ext.group(1) if ext else None
    return chain


def find(chain, name):
    for lines in chain:
        i = definition(lines, name)
        if i is not None:
            return lines, i
    return None, None


def derive_reason(module, classname, method):
    chain = class_chain(module, classname)
    lines, i = find(chain, method)
    if lines is not None:
        guards = [ANNOTATION.match(lines[j]).group(1).strip() for j in range(max(0, i - 6), i)
                  if ANNOTATION.match(lines[j])]
        block = body(lines, i)
        guards += assumes(block)
        if guards:
            return "assumption/condition not met in test: " + " ; ".join(dict.fromkeys(guards))
        for callee in dict.fromkeys(re.findall(r"\b(\w+)\s*\(", "\n".join(block[1:]))):
            if callee in KEYWORDS or callee.startswith("assert"):
                continue
            # every definition and overload up the chain: an override may delegate to super's
            # assumption, and a test method often delegates to its own (Bootstrap, Bootstrap) overload
            found = [a for clines in chain for ci in definitions(clines, callee)
                     for a in assumes(body(clines, ci))]
            if found:
                return f"assumption not met in {callee}(): " + " ; ".join(dict.fromkeys(found))
    for lines in chain:
        for j, line in enumerate(lines):
            if re.search(r"@(BeforeEach|BeforeAll)\b", line):
                k = next((k for k in range(j + 1, min(j + 4, len(lines))) if "(" in lines[k]), None)
                found = assumes(body(lines, k)) if k is not None else []
                if found:
                    return "assumption not met in test setup: " + " ; ".join(dict.fromkeys(found))
    return f"aborted by an assumption in a helper the test calls ({classname.split('.')[-1]}#{method})"


per_module = collections.OrderedDict()
skipped = collections.OrderedDict()
for path in reports:
    module = os.path.relpath(path, root).split(os.sep)[0]
    try:
        suite = ET.parse(path).getroot()
    except ET.ParseError as exc:
        print(f"Could not parse {path}: {exc}")
        continue
    counts = per_module.setdefault(module, collections.Counter())
    for case in suite.iter("testcase"):
        classname = case.get("classname") or ""
        method = re.split(r"[(\[]", case.get("name") or "")[0]
        counts["tests"] += 1
        if case.find("failure") is not None:
            counts["failures"] += 1
        elif case.find("error") is not None:
            counts["errors"] += 1
        elif case.find("skipped") is not None:
            counts["skipped"] += 1
            message = (case.find("skipped").get("message") or "").strip().splitlines()
            reason = message[0] if message else derive_reason(module, classname, method)
            reason = re.sub(r"\s+", " ", reason)[:240]
            skipped.setdefault(reason, []).append(f"{classname.split('.')[-1]}#{method}")
        else:
            counts["passed"] += 1
totals = collections.Counter()
for counts in per_module.values():
    totals.update(counts)


def h2spec_report():
    """h2spec counts the cases listed in testsuite-http2/pom.xml <excludeSpecs> as failed and
    the plugin then ignores them; show that every failed case is on that list."""
    if not os.path.exists(build_output):
        return
    with open(build_output, encoding="utf-8", errors="replace") as fh:
        out = fh.read()
    summary = re.findall(r"^\d+ tests, \d+ passed, \d+ skipped, \d+ failed\s*$", out, re.M)
    if not summary:
        return
    pom = os.path.join(root, "testsuite-http2", "pom.xml")
    excludes = []
    if os.path.exists(pom):
        with open(pom, encoding="utf-8") as fh:
            excludes = [e.replace("&quot;", '"') for e in
                        re.findall(r"<excludeSpec>[^<]*? - ([^<]*)</excludeSpec>", fh.read())]
    failed = [m.strip() for m in re.findall("× \\d+: (.*)", out)]
    unexpected = [f for f in failed if f not in excludes]
    verdict = ("all on upstream's <excludeSpecs> list in testsuite-http2/pom.xml (known RFC 7540 deviations "
               "the plugin reports as ignored): " if not unexpected
               else f"NOT all on <excludeSpecs>, unexpected: {unexpected}; failed: ")
    print(f"h2spec: {summary[-1].strip()}; the {len(failed)} failed cases are {verdict}" + "; ".join(failed))


print("=" * 72)
print("Test results per module (surefire + failsafe XML reports)")
for module, c in per_module.items():
    print(f"  {module}: tests={c['tests']} passed={c['passed']} failures={c['failures']} "
          f"errors={c['errors']} skipped={c['skipped']}")
h2spec_report()
print(f"Skipped tests by reason ({totals['skipped']} skipped, {len(skipped)} reasons; count: reason -> tests):")
budget = 9000
for reason, names in sorted(skipped.items(), key=lambda kv: -len(kv[1])):
    uniq = list(dict.fromkeys(names))
    shown = ", ".join(uniq[:2]) + (f" +{len(uniq) - 2} more" if len(uniq) > 2 else "")
    line = f"  SKIPPED {len(names)}: {reason} -> {shown}"[:400]
    budget -= len(line)
    print(line if budget >= 0 else f"  SKIPPED {len(names)}: {reason}")
if os.environ.get("SEAL_REPORT_NOTE"):
    print("NOTE on skips: " + os.environ["SEAL_REPORT_NOTE"])
print(f"TOTAL: {len(reports)} test classes, tests run={totals['tests']}, passed={totals['passed']}, "
      f"failures={totals['failures']}, errors={totals['errors']}, skipped={totals['skipped']}")
print("=" * 72)
