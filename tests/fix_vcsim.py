"""Patches a vcsim bug: an unset property must come back empty, not as another message type."""

import sys

path = sys.argv[1] + "/simulator/property_collector.go"
with open(path) as f:
    text = f.read()
old = "\t\t\treturn body\n\t\t}\n\t\treturn res\n\t}\n\n\tbody.Res = &internal.FetchResponse{"
if text.count(old) != 1:
    sys.exit("vcsim has changed; check whether this patch is still needed")
with open(path, "w") as f:
    f.write(text.replace(old, old.replace("return res", "body.Res = &internal.FetchResponse{}\n\t\treturn body")))
