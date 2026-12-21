import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace as NS
import giveaways as g


class GiveawayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.draw = dict(id='a'*32, title='Розыгрыш', channels=['@memasnekit'], ends=1900000000000, prizes=[2,1],kind='any')
        self.bot = NS(get_chat_member=AsyncMock(return_value=NS(status='member')),send_message=AsyncMock())
        self.msg = NS(chat=NS(type='private', id=12),bot=self.bot,answer=AsyncMock())

    @patch.object(g,'KEY','fake')
    @patch.object(g,'call')
    async def test_forwardable_post_never_joins(self, call):
        call.return_value=self.draw
        await g.enter(self.msg,12,'drawpost_'+self.draw['id'],'@memasnekit','')
        self.assertEqual(call.await_count,1)
        args=self.msg.answer.await_args
        url=args.kwargs['reply_markup'].inline_keyboard[0][0].url
        self.assertIn(url,args.args[0])
        self.assertTrue(url.endswith('draw_'+self.draw['id']))

    @patch.object(g,'KEY','fake')
    @patch.object(g,'call')
    async def test_membership_and_link(self, call):
        call.side_effect=[self.draw, self.draw, {'n':2}]
        self.bot.get_chat_member.return_value=NS(status='left')
        await g.enter(self.msg,12,'draw_'+self.draw['id'],'@memasnekit','')
        self.assertEqual(call.await_count,1)
        self.bot.get_chat_member.return_value=NS(status='member')
        await g.enter(self.msg,12,'draw_'+self.draw['id'],'@memasnekit','')
        call.assert_awaited_with('join', id=self.draw['id'], uid=12)
        self.assertIn('№2',self.msg.answer.await_args.args[0])

    @patch.object(g,'call')
    async def test_error_does_not_disqualify(self,call):
        call.return_value={'verify':dict(self.draw,uid='12',n=1)}
        self.bot.get_chat_member.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):
            await g.tick(self.bot,'@memasnekit')
        self.assertEqual(call.await_count,1)

    @patch.object(g,'call')
    async def test_private_award(self,call):
        call.side_effect=[{'award':dict(self.draw,uid='12',n=1,quota=2,place=1,link='https://memnik.ru/')},{}]
        await g.tick(self.bot,'@memasnekit')
        self.assertEqual(self.bot.send_message.await_args.args[0],12)
        call.assert_awaited_with('sent',id=self.draw['id'],n=1,ok=True)

class GiftLoginTests(unittest.IsolatedAsyncioTestCase):
    @patch.object(g, 'call')
    async def test_login_private_only(self, call):
        msg = NS(chat=NS(type='group', id=12), answer=AsyncMock())
        await g.gift_login(msg, 12)
        call.assert_not_awaited()
        msg.chat.type = 'private'
        call.return_value = {'code': 'a' * 24}
        await g.gift_login(msg, 12)
        call.assert_awaited_once_with('telegramCode', uid=12)
        self.assertIn('a' * 24, msg.answer.await_args.args[0])
