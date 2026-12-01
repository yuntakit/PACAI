import pytest

from pacai import MessageBuilder, Session


@pytest.mark.parametrize(
    ('client_offer', 'agent_offer', 'selection', 'expected'),
    [
        ({}, None, {}, 'requiere el hello'),
        ({'versions': ['0.2']}, {}, {}, 'sin versión común'),
        ({'versions': ['0.3', '0.2']}, {'versions': ['0.2', '0.3']},
         {'version': '0.2'}, 'primera versión común'),
        ({}, {}, {'profiles': ['work']}, 'intersección'),
        ({'extensions': ['alfalfa']}, {'extensions': ['alfalfa']}, {}, 'intersección'),
    ],
)
def test_incompatible_negotiation_never_starts_the_session(client_offer, agent_offer, selection, expected):
    client = MessageBuilder('client')
    agent = MessageBuilder('agent', client.session)
    session = Session()
    hello = client.hello(**client_offer)
    assert session.feed(hello) == []
    if agent_offer is not None:
        assert session.feed(agent.hello(**agent_offer)) == []
    assert any(expected in problem for problem in session.feed(agent.session_started(hello['id'], **selection)))
    assert not session.started


def test_resume_cannot_change_version():
    client = MessageBuilder('client')
    agent = MessageBuilder('agent', client.session)
    first = client.hello()
    resume = client.hello(resume_after_seq=2)
    problems = Session.check([
        first, agent.hello(), agent.session_started(first['id']), resume,
        agent.session_started(resume['id'], resumed=True, version='0.2', resume_after_seq=1),
    ])
    assert any('cambia la versión negociada' in problem for problem in problems)
