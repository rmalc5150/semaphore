from pathlib import Path
import ast, re, shutil
root=Path('/home/ec2-user/data-collection-processing')
folder=Path(__file__).parent
out=folder/'runtime'; out.mkdir(exist_ok=True)
S={
 'news_operations','news_collection','finlight_backfill','news_athena','window_publication',
 'finlight_content','finlight_content_backfill','source_pauses','collection_storage','streaming_release',
 'constellation.shared_limits',
}
done=set()
while S:
 name=S.pop()
 if name in done: continue
 py=Path(name.replace('.','/')+'.py')
 f=root/py
 if not f.is_file(): continue
 done.add(name)
 (out/py).parent.mkdir(parents=True,exist_ok=True)
 t=f.read_text()
 (out/py).write_text(t)
 for n in ast.walk(ast.parse(t)):
  names=([q.name for q in n.names] if isinstance(n,ast.Import) else
         [n.module] if isinstance(n,ast.ImportFrom) and n.module and not n.level else [])
  S.update(j for j in names if j not in done and not j.startswith('metadata_engine'))
conf=out/'config'; conf.mkdir(exist_ok=True)
for name in ('finlight-backfill','finlight-content-backfill','news-collection','news-history-finlight',
 'news-history-marketaux','news-operations','news-athena','sectors.v1','collection-storage.s3','source-pauses'):
 shutil.copyfile(root/'config'/(name+'.json'),conf/(name+'.json'))
(out/'schemas').mkdir(exist_ok=True)
shutil.copyfile(root/'schemas/research-data.schema.json',out/'schemas/research-data.schema.json')
for f in (folder/'src').glob('*.py'): shutil.copyfile(f,out/f.name)
shutil.copyfile(folder/'install-content-deps.sh',out/'install-content-deps.sh')
shutil.copyfile(folder/'src/finlight-december.json',conf/'finlight-december.json')
def edit(file,*replacements):
 p=out/file; s=p.read_text()
 for old,new in replacements:
  assert s.count(old)==1,(file,old,s.count(old))
  s=s.replace(old,new)
 p.write_text(s)
edit('news_operations.py',
 ('for provider in sorted(self.daily[\'providers\']):',
  "for provider in getattr(self,'selected_providers',sorted(self.daily['providers'])):"),
 ("if provider == 'finlight' and mode == 'daily' else {}",
  "if provider == 'finlight' and (mode == 'daily' or getattr(self,'finlight_archive_slices',False)) else {}"))
edit('news_collection.py',
 ("and provider == 'finlight' and mode == 'daily':","and provider == 'finlight':"),
 ("                            capture = client.fulltext_capture.get(row, historical=mode == 'historical')",
 """                            if getattr(client, 'defer_full_text', False):
                                raise SourceIssue('fulltext_deferred_to_content_worker',True)
                            capture = client.fulltext_capture.get(row, historical=mode == 'historical')"""))
edit('window_publication.py',
 ('max_windows=2,window_ids=None):','max_windows=2,window_ids=None,explicit_order=False):'),
 ("for wid in sorted(set(window_ids))","for wid in (dict.fromkeys(window_ids) if explicit_order else sorted(set(window_ids)))"),
 ("ordered = queued if bounded_scan else sorted","ordered = queued if (bounded_scan or explicit_order) else sorted"))
print(len(done),"modules staged")
