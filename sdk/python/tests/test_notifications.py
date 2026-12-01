import pytest

from pacai import MessageBuilder, Session, is_valid


def test_builders_offer_04_but_can_start_the_session_on_03():
    client = MessageBuilder('client')
    agent = MessageBuilder('agent', client.session)
    hello = client.hello(versions=['0.4', '0.3'], profiles=['notifications'])
    assert Session.check([hello, agent.hello(), agent.session_started(hello['id'])]) == []


def test_profile_is_filtered_when_both_offer_it_but_choose_03():
    client = MessageBuilder('client')
    agent = MessageBuilder('agent', client.session)
    options = {'versions': ['0.3', '0.4'], 'profiles': ['notifications']}
    hello = client.hello(**options)
    assert Session.check([hello, agent.hello(**options), agent.session_started(hello['id'])]) == []


def test_notice_builders_and_version_switch_keep_sequences():
    client = MessageBuilder('client')
    agent = MessageBuilder('agent', client.session)
    options = {'versions': ['0.4', '0.3'], 'profiles': ['notifications']}
    hello = client.hello(**options)
    greeting = agent.hello(**options)
    agent = MessageBuilder('agent', agent.session, version='0.4', start_seq=agent.seq)
    client = MessageBuilder('client', client.session, version='0.4', start_seq=client.seq)
    started = agent.session_started(hello['id'], profiles=['notifications'])
    notice = agent.notification('n_00000001', 'Precios actualizados', 'La papa bajó de precio.')
    ack = client.notification_ack(notice, 'delivered')
    answer = client.input('Dame el detalle', in_reply_to_notification='n_00000001')
    withdrawn = agent.notification_withdrawn('n_00000001', 'handled_elsewhere')
    assert Session.check([hello, greeting, started, notice, ack, answer, withdrawn]) == []
    assert not is_valid({**notice, 'pacai': '0.3'})
    assert not is_valid({**ack, 'reply_to': None})
    with pytest.raises(ValueError, match='new_run'):
        client.input('Dame el detalle', mode='steer', in_reply_to_notification='n_00000001')


def test_notifications_cannot_be_built_on_03():
    with pytest.raises(ValueError, match='0.4'):
        MessageBuilder('agent').notification('n_00000001', 'Precios', 'Han cambiado.')


def test_notice_title_must_fit_on_one_line():
    notice = MessageBuilder('agent', version='0.4').notification('n_00000001', 'Precios\n', 'Han cambiado.')
    assert not is_valid(notice)
