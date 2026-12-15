"""Frozen helper adapter: held root identity checked on open and before first effect."""
import os
from pathlib import Path
from protocol import Refusal, root_identity

class BoundaryOS:
    def __init__(self,root,held_fd,pre_effect):
        self.root=Path(root); self.held_fd=held_fd; self.pre_effect=pre_effect
        s=os.fstat(held_fd); self.expected=(s.st_dev,s.st_ino)
        self.root_open_verified=False; self.effect_verified=False; self.opened_identity=None
    def __getattr__(self,name):
        if name in {'mkdir','write','symlink','replace','rename','fchmod','fchown','unlink'}:
            def mutation(*args,**kwargs):
                if not self.root_open_verified: raise Refusal('effect before verified helper root open')
                root_identity(self.root,self.held_fd)
                if not self.effect_verified:
                    self.pre_effect(); self.effect_verified=True
                return getattr(os,name)(*args,**kwargs)
            return mutation
        return getattr(os,name)
    def open(self,path,flags,*args,**kwargs):
        is_root=isinstance(path,(str,Path)) and Path(path).absolute()==self.root
        if flags & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC):
            if not self.root_open_verified: raise Refusal('write-open before verified rootfd')
            root_identity(self.root,self.held_fd)
            if not self.effect_verified: self.pre_effect(); self.effect_verified=True
        fd=os.open(path,flags,*args,**kwargs)
        if is_root:
            try:
                s=os.fstat(fd)
                if (s.st_dev,s.st_ino)!=self.expected: raise Refusal('actual helper rootfd differs from pinned/held rootfd')
                self.opened_identity={'device':s.st_dev,'inode':s.st_ino}
                self.root_open_verified=True
            except BaseException: os.close(fd); raise
        return fd

def bind_helper(helper,root,held_fd,pre_effect):
    adapter=BoundaryOS(root,held_fd,pre_effect)
    helper.os=adapter
    return adapter
