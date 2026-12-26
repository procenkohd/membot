import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch
from PIL import Image
from io import BytesIO
import web_stickers as w

class StickerTests(unittest.IsolatedAsyncioTestCase):
    async def test_offer_confirm(self):
        uid = Obj(id=112)
        msg = Obj(text='https://t.me/addstickers/TestPack', sticker=None, from_user=uid,
                  answer=AsyncMock(), edit_text=AsyncMock())
        await w.offer(msg)
        ticket = w.pending[uid.id][0]
        img = BytesIO()
        Image.new('RGBA',(512,512),'purple').save(img,'WEBP')
        pack = Obj(name='TestPack',title='Тест',stickers=[Obj(is_animated=False,is_video=False,file_id='q')])
        bot = Obj(download=AsyncMock(return_value=img),get_sticker_set=AsyncMock(return_value=pack))
        cb = Obj(from_user=uid,message=msg,bot=bot,data='packyes:'+ticket,answer=AsyncMock())
        with patch.object(w.giveaways,'call',AsyncMock(return_value={'count':1})) as call:
            await w.confirm(cb)
            self.assertEqual(call.await_args.kwargs['uid'],112)
            self.assertTrue(call.await_args.kwargs['items'][0].startswith('UklGR'))
            await w.confirm(cb)
            self.assertEqual(call.await_count,1)
