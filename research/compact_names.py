"""Mechanical compaction: indent of 1, locals and program functions renamed to the shortest names."""
import re,sys,collections,keyword,itertools,string
s=open(sys.argv[1]).read()
s=re.sub(r"(?m)^( +)",lambda m:" "*(len(m[1])//4),s)
def names(skip):
    a=string.ascii_letters
    for n in itertools.count(1):
        for t in itertools.product(a,repeat=n):
            x="".join(t)
            if x not in skip and not keyword.iskeyword(x): yield x
TOK=re.compile(r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|(?<![\w.])[A-Za-z_]\w*")
parts=re.split(r"(?m)^(?=def )",s); fn=[re.match(r"def (\w+)\(",p) for p in parts]
glob={m[1] for m in fn if m}
ids=collections.Counter()
for p in parts:
    for t in TOK.findall(p):
        if t[0] not in "\"'": ids[t]+=1
loc=re.compile(r"(v\d+|_i\d\w*|_[a-z]+\d+|_t|_m_\w+)$")
other={t for t in ids if not loc.match(t) and t not in glob}
g=names(other); G={}
for f,_ in ids.most_common():
    if f in glob and f!="main" and not f.startswith("__"):
        G[f]=next(x for x in map("_".__add__,g) if x not in ids)
G={k:v for k,v in G.items() if len(v)<len(k)}
used=other|set(G.values())|glob
out=[]
for p,m in zip(parts,fn):
    if not m: out.append(TOK.sub(lambda t:G.get(t[0],t[0]),p)); continue
    c=collections.Counter(t for t in TOK.findall(p) if t[0] not in "\"'" and loc.match(t) and t not in glob)
    if re.search(r"^\s*(global|nonlocal) ",p,re.M):
        for l in re.findall(r"(?:global|nonlocal) (.*)",p):
            for x in l.split(","): c.pop(x.strip(),None)
    n=names(used); L={v:next(n) for v,_ in c.most_common()}
    out.append(TOK.sub(lambda t:t[0] if t[0][0] in "\"'" else L.get(t[0]) or G.get(t[0],t[0]),p))
open(sys.argv[2],"w").write("".join(out))
