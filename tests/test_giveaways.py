import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace as NS
import giveaways as g


class GiveawayTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirmation_retries_transient_error(self):
        with patch.object(g, '_post', side_effect=[TimeoutError(), {'state':'approved'}]) as post:
            self.assertEqual(await g.call('tgConfirm', uid=123, id='a'*32), {'state':'approved'})
            self.assertEqual(post.await_count, 2)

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
        ticket = 'a'*32
        await g.site_login(msg, 12, ticket)
        call.assert_not_awaited()
        msg.chat.type = 'private'
        call.return_value = {'state':'waiting','mark':'🍒 🍔 🍏'}
        await g.site_login(msg, 12, ticket)
        call.assert_awaited_once_with('tgPrompt', uid=12, id=ticket)
        kb = msg.answer.await_args.kwargs['reply_markup']
        msg.edit_text = AsyncMock()
        cb = NS(message=msg, from_user=NS(id=12), answer=AsyncMock(), data=kb.inline_keyboard[0][0].callback_data)
        call.return_value = {'state':'approved'}
        await g.confirm_login(cb)
        call.assert_awaited_with('tgConfirm', uid=12, id=ticket)
        msg.edit_text.assert_awaited_once_with('Вход подтверждён. Вернись на сайт.')
