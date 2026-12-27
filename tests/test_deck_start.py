"""Reader may set a verified starting page without writing or unlocking a deck."""
from types import SimpleNamespace
import pytest
from test_reading import Problem
from behtml.reader import slide_start

def test_page_hook_preserves_original(tmp_path):
    before=b'A'*260000+b'opts.page || 0; function playOffline() {'
    hook=b'dispose = play(pack.deck, id=>pack.assets[id],stage,controls,{'
    tail=b'}); } Classpage.playOffline();'
    f=tmp_path/'test.html'
    f.write_bytes(before+hook+tail)
    item=SimpleNamespace(meta=dict(pages=[dict(id='a'),dict(id='b_2')]))
    assert slide_start(f,item,1)is None
    offset,size,data=slide_start(f,item,2)
    assert offset==len(before) and size==len(hook)
    assert b'pack.deck.order[1]!=="b_2"'in data and data.endswith(b'page:1,')
    assert f.read_bytes()==before+hook+tail
    with pytest.raises(Problem):slide_start(f,item,3)
    item.meta['pages'][1]['id']='x < invalid'
    with pytest.raises(Problem):slide_start(f,item,2)

def test_deck_without_page_api_cannot_claim_jump(tmp_path):
    f=tmp_path/'unknown.html'
    f.write_text('unsupported',encoding='utf8')
    item=SimpleNamespace(meta=dict(pages=[dict(id='a'),dict(id='b')]))
    assert slide_start(f,item,1)is None
    with pytest.raises(Problem):slide_start(f,item,2)
