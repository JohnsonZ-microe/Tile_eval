"""Complete byte-backed tables; no lazy row synthesis or persistent GPU cache.

Lookup runs inside the caller's measured retained-GPU stage, including CPU
gather, index D2H, blocking H2D and Engram dequantization.
"""
import hashlib
import json
import mmap
import os
from pathlib import Path
import torch

POLICY='complete-mmap-blocking-gather-v1'
DTYPES={'bfloat16':torch.bfloat16,'float32':torch.float32,'float8_e4m3fn':torch.float8_e4m3fn}
DTYPES['float8_e8m0fnu']=getattr(torch,'float8_e8m0fnu',torch.uint8)

def digest(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def archive_table(path, blocks, rows, columns, dtype, origin):
    """Materialize every row exactly once, then seal full and block hashes."""
    path=Path(path)
    if min(rows,columns)<=0 or dtype not in DTYPES or not origin:raise ValueError('invalid table contract')
    path.parent.mkdir(parents=True,exist_ok=True);seen=0;chunks=[]
    with path.open('xb') as out:
        for block in blocks:
            if block.device.type!='cpu' or block.dtype!=DTYPES[dtype] or block.ndim!=2 or block.shape[1]!=columns:
                raise ValueError('table chunk dtype/device/shape mismatch')
            if not len(block) or seen+len(block)>rows:raise ValueError('extra/empty table rows')
            data=block.contiguous().view(torch.uint8).numpy().tobytes()
            chunks.append(dict(offset=out.tell(),bytes=len(data),first_row=seen,rows=len(block),sha256=hashlib.sha256(data).hexdigest()))
            out.write(data);seen+=len(block)
        if seen!=rows:raise ValueError('incomplete table; no seal created')
        out.flush();os.fsync(out.fileno())
    manifest=dict(schema=1,policy=POLICY,file=path.name,rows=rows,columns=columns,dtype=dtype,
        bytes=path.stat().st_size,sha256=digest(path),chunks=chunks,origin=origin,complete=True)
    with path.with_suffix(path.suffix+'.json').open('x',encoding='utf-8') as out:json.dump(manifest,out,indent=2)
    return manifest

def verify_table(path, manifest, full=True):
    path=Path(path);size=torch.empty((),dtype=DTYPES[manifest['dtype']]).element_size()
    if manifest.get('policy')!=POLICY or manifest.get('complete') is not True or path.name!=manifest['file']:
        raise ValueError('unsealed table/storage policy')
    if path.stat().st_size!=manifest['bytes'] or manifest['bytes']!=manifest['rows']*manifest['columns']*size:
        raise ValueError('full table byte count mismatch')
    offset=rows=0
    with path.open('rb') as f:
        for chunk in manifest['chunks']:
            if chunk['offset']!=offset or chunk['first_row']!=rows or chunk['bytes']!=chunk['rows']*manifest['columns']*size:
                raise ValueError('table chunks have gap/overlap')
            if full and hashlib.sha256(f.read(chunk['bytes'])).hexdigest()!=chunk['sha256']:raise ValueError('table chunk corrupted')
            offset+=chunk['bytes'];rows+=chunk['rows']
    if offset!=manifest['bytes'] or rows!=manifest['rows']:raise ValueError('missing table chunks')
    if full and digest(path)!=manifest['sha256']:raise ValueError('table digest mismatch')
    return True

class MappedTable:
    def __init__(self, path, manifest, buffer_bytes=8*1024*1024):
        self.path=Path(path);self.manifest=manifest;verify_table(path,manifest)
        self.dtype=DTYPES[manifest['dtype']];self.row_bytes=manifest['columns']*torch.empty((),dtype=self.dtype).element_size()
        if buffer_bytes<self.row_bytes:raise ValueError('buffer cannot hold one complete row')
        self.chunk_rows=buffer_bytes//self.row_bytes
        self.file=self.path.open('rb');self.mapping=mmap.mmap(self.file.fileno(),0,access=mmap.ACCESS_COPY)
        self.raw=torch.frombuffer(self.mapping,dtype=torch.uint8).reshape(manifest['rows'],self.row_bytes)
        self.identity=(self.path.stat().st_ino,self.path.stat().st_size,self.path.stat().st_mtime_ns)
        self.last_lookup=None

    def lookup(self, indices, device=None):
        if indices.dtype not in (torch.int32,torch.int64):raise ValueError('integer table indices required')
        device=torch.device(device) if device is not None else indices.device
        ids=indices.detach().to(device='cpu',dtype=torch.int64).contiguous().reshape(-1)
        if ids.numel() and (int(ids.min())<0 or int(ids.max())>=self.manifest['rows']):raise IndexError('table index out of range')
        current=(self.path.stat().st_ino,self.path.stat().st_size,self.path.stat().st_mtime_ns)
        if current!=self.identity:raise ValueError('sealed table changed during run')
        output=torch.empty((len(ids),self.manifest['columns']),dtype=self.dtype,device=device)
        chunks=0
        for start in range(0,len(ids),self.chunk_rows):
            selected=torch.index_select(self.raw,0,ids[start:start+self.chunk_rows]).contiguous()
            if device.type=='cuda':selected=selected.pin_memory()
            output[start:start+len(selected)].copy_(selected.view(self.dtype).to(device,non_blocking=False))
            chunks+=1
        self.last_lookup=dict(policy=POLICY,rows=len(ids),bytes=len(ids)*self.row_bytes,chunks=chunks,
                              persistent_gpu_cache=False,prefetch=False,blocking=True)
        return output.reshape(*indices.shape,self.manifest['columns'])

    def close(self):
        del self.raw;self.mapping.close();self.file.close()

class EngramTable:
    def __init__(self, weight, scale, block_size):
        if weight.manifest['dtype']!='float8_e4m3fn' or scale.manifest['dtype']!='float8_e8m0fnu':raise ValueError('Engram storage dtype mismatch')
        if weight.manifest['rows']!=scale.manifest['rows'] or weight.manifest['columns']!=scale.manifest['columns']*block_size:
            raise ValueError('Engram weight/scale geometry mismatch')
        self.weight=weight;self.scale=scale;self.block_size=block_size

    def lookup(self, indices, device=None):
        values=self.weight.lookup(indices,device);scales=self.scale.lookup(indices,device)
        if scales.dtype==torch.uint8:
            if scales.device.type!='cpu':raise ValueError('GPU runtime must support native E8M0 scale dtype')
            raw=scales;scales=torch.pow(2.,raw.float()-127).masked_fill(raw==255,float('nan'))
        values=values.float().unflatten(-1,(-1,self.block_size))*scales.float().unsqueeze(-1)
        return values.flatten(-2).to(torch.bfloat16)

class MappedEmbedding(torch.nn.Module):
    """Drop-in PLE table. Meta metadata keeps the caller's real index device."""
    def __init__(self, table):
        super().__init__();self.table=table
        if table.manifest['dtype']!='bfloat16':raise ValueError('PLE table must retain BF16 storage')
        self.num_embeddings=table.manifest['rows'];self.embedding_dim=table.manifest['columns']
        self._weight_metadata=torch.empty((self.num_embeddings,self.embedding_dim),dtype=table.dtype,device='meta')

    @property
    def weight(self):return self._weight_metadata

    def forward(self, indices):return self.table.lookup(indices)

class MappedEngramEmbedding(torch.nn.Module):
    """Single-device counterpart of frozen ParallelEngramEmbedding, including mask."""
    def __init__(self, table):
        super().__init__();self.table=table
        self.num_embeddings=table.weight.manifest['rows'];self.dim=table.weight.manifest['columns']
        self.block_size=table.block_size

    def forward(self, indices):
        mask=(indices<0)|(indices>=self.num_embeddings)
        local=indices.masked_fill(mask,0)
        return self.table.lookup(local).masked_fill(mask.unsqueeze(-1),0)
