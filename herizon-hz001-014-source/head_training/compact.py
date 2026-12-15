"""Tiny neural advisory encoders with stable hashed word/subword features."""
import hashlib
import re

import torch
from torch import nn

BUCKETS = 16384
DIMENSION = 64
TOKENS = 96


def words(text):
    return re.findall(r'[a-z0-9_./-]+', str(text).casefold())


def encode(text):
    tokens = words(text)
    features = tokens + ['@'+w[i:i+3] for w in tokens if len(w)>3 for i in range(min(8,len(w)-2))]
    ids = [1 + int.from_bytes(hashlib.blake2s(t.encode(), digest_size=4).digest(), 'little') % (BUCKETS-1)
           for t in features[:TOKENS]]
    return ids + [0]*(TOKENS-len(ids))


def lexical_features(query, context):
    q,c = set(words(query)), set(words(context))
    common=len(q&c)
    return [common/max(1,len(q)), common/max(1,len(c)), common/max(1,len(q|c)),
            min(len(q),100)/100, min(len(c),500)/500, float(str(query).casefold() in str(context).casefold()),
            float(bool(q) and q<=c), min(common,30)/30]


class CompactHead(nn.Module):
    def __init__(self, classes, pair=False):
        super().__init__()
        self.pair=pair
        self.embedding=nn.Embedding(BUCKETS,DIMENSION,padding_idx=0)
        self.output=nn.Sequential(nn.Linear(DIMENSION*4+8 if pair else DIMENSION,128),
                                  nn.GELU(),nn.Dropout(.15),nn.Linear(128,classes))

    def pool(self, ids):
        mask=(ids!=0).unsqueeze(-1)
        return (self.embedding(ids)*mask).sum(1)/mask.sum(1).clamp_min(1)

    def forward(self, ids, context=None, lexical=None):
        x=self.pool(ids)
        if self.pair:
            y=self.pool(context)
            x=torch.cat((x,y,(x-y).abs(),x*y,lexical),dim=1)
        return self.output(x)
