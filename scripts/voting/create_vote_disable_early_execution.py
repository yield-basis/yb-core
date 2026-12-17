#!/usr/bin/env python3
"""
Create a DAO vote which turns off early execution in the Aragon TokenVoting plugin.

The plugin was deployed with votingMode = EarlyExecution (see scripts/deploy_with_token_distribution.py: "Switch 1->0
after 1st markets are seeded"): a proposal whose support is already decided (enough Yes votes that the remaining
voting power cannot flip it) and which has reached min participation can be executed before its voting period ends.
This vote switches the plugin to Standard mode: every proposal then runs its full voting period (minDuration,
7 days) before it can be executed.

Only votingMode changes. Support threshold, min participation, min duration and min proposer voting power are read
from chain and passed through unchanged.

A proposal stores its voting mode when it is created. Proposals created before this vote executes (this one
included) keep early execution. The new mode applies to proposals created after that.

Fork mode, on a fork at head: creates this proposal, has veYB whales vote Yes and executes it early through the
plugin (it is still EarlyExecution), checks the new settings, then creates another proposal and checks that it
is in Standard mode: with the same Yes votes it cannot be executed until its voting period ends.

    python scripts/voting/create_vote_disable_early_execution.py           # create the vote
    python scripts/voting/create_vote_disable_early_execution.py --fork    # simulate on a fork
"""

import boa
import os
import sys
import json
import requests

from eth_account import account
from collections import namedtuple
from getpass import getpass
from networks import NETWORK
from networks import PINATA_TOKEN


FORK = "--fork" in sys.argv[1:]

VOTING_PLUGIN = "0x2be6670DE1cCEC715bDBBa2e3A6C1A05E496ec78"
DAO = "0x42F2A41A0D0e65A440813190880c8a65124895Fa"

STANDARD = 0
EARLY_EXECUTION = 1
VOTING_MODES = {0: "Standard", 1: "EarlyExecution", 2: "VoteReplacement"}

VOTE_YES = 2

# Holder with voting power, used only as the proposal creator in fork mode.
# In production the proposal is created by the yb-deployer account.
USER = "0xa39E4d6bb25A8E55552D6D9ab1f5f8889DDdC80d"

# Largest veYB voters (from find_ve_voters.py), fork mode only: together they hold over 55% of the voting power,
# enough to reach early support.
TEST_VOTERS = [
    "0xD10782f4D4fE20f5E15f3347E5D59aB3eC6D63d6",
    "0xb75BB762e5D62ca8f23FAbC87b1f651d0171d521",
    "0x0070D9adC687a28FBAcC0a0Aab24B90c037AD24e",
    "0x0000000C90799449af8eE0B240Da639144a36C6A",
    "0x29B6a3512FafeAce91433D278503ABC3D5aB5d12",
    "0x64A0f7Ca6efbFDaF975B5127650EC9f175182d7b",
    "0x2DE99955fA0318556f3542E71421EFD1BCF3293a",
    "0xc64566f526F09eEeFbd284760D0E1b94c6e69fc8",
    "0xb373e9C6D3Ad91eD03AA4b3C8106e68Bf3de192f",
    "0xC2059e0F6C4c1D441BAf295BC6Ea15cE24c71701",
    "0x2029Df02833eb9cd83A5143AbfE5d65BC4B46A16",
    "0xEeee8f503bCF020bc0909D35FBAbEe9ffD24641a",
    "0xaE922Cea2323fD75a31e28d10E0c84F49e1Fb6b7",
    "0xc900C3EFDC7d790f50b0B43b0c4206F8141a77eC",
    "0x52658B966801D8ddB6f49c886557084EC459Aa27",
    "0x53F8Ef5B139824C85d3f837C6b535470bFBFEeE3",
    "0xfF642740228d6abe9786612A421C0B1b859f0793",
    "0x0ca0e5c9f426d1e3EF1f568862716c68b1f44a01",
    "0x9cB95F0Fa3dB70eb15D1505d3c73a55766A1Ec89",
    "0x387ACB7f56A6f29137a21d7Eb755A3F638cab45B",
]

Proposal = namedtuple("Proposal", ["metadata", "actions", "allowFailureMap", "startDate", "endDate", "voteOption",
                                   "tryEarlyExecution"])
Action = namedtuple("Action", ["to", "value", "data"])
VotingSettings = namedtuple("VotingSettings", ["votingMode", "supportThreshold", "minParticipation", "minDuration",
                                               "minProposerVotingPower"])

DAO_ABI = json.dumps([
    {"name": "hasPermission", "stateMutability": "view", "type": "function",
     "inputs": [{"name": "_where", "type": "address"}, {"name": "_who", "type": "address"},
                {"name": "_permissionId", "type": "bytes32"}, {"name": "_data", "type": "bytes"}],
     "outputs": [{"type": "bool"}]},
])


def pin_to_ipfs(content: dict):
    url = "https://api.pinata.cloud/pinning/pinJSONToIPFS"
    headers = {
        "Authorization": f"Bearer {PINATA_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "pinataContent": content,
        "pinataMetadata": {"name": "pinnie.json"},
        "pinataOptions": {"cidVersion": 1},
    }

    response = requests.request("POST", url, json=payload, headers=headers)
    assert 200 <= response.status_code < 400

    return 'ipfs://' + response.json()["IpfsHash"]


def account_load(fname):
    path = os.path.expanduser(os.path.join('~', '.brownie', 'accounts', fname + '.json'))
    with open(path, 'r') as f:
        pkey = account.Account.decrypt(json.load(f), getpass())
        return account.Account.from_key(pkey)


def vote_yes_until(voting, pid, condition):
    cast = 0
    for voter in TEST_VOTERS:
        if condition():
            break
        if not voting.canVote(pid, voter, VOTE_YES):
            continue
        with boa.env.prank(voter):
            voting.vote(pid, VOTE_YES, False)
        cast += 1
    assert condition(), f"condition not reached after {cast} whale votes"
    print(f"  {cast} whale(s) voted Yes")


def read_settings(voting):
    return VotingSettings(
        votingMode=voting.votingMode(),
        supportThreshold=voting.supportThreshold(),
        minParticipation=voting.minParticipation(),
        minDuration=voting.minDuration(),
        minProposerVotingPower=voting.minProposerVotingPower())


def print_settings(label, s):
    print(f"{label}:")
    print(f"  votingMode:             {s.votingMode} ({VOTING_MODES.get(s.votingMode, '?')})")
    print(f"  supportThreshold:       {s.supportThreshold / 1e4:.2f}%")
    print(f"  minParticipation:       {s.minParticipation / 1e4:.2f}%")
    print(f"  minDuration:            {s.minDuration / 86400:g} days")
    print(f"  minProposerVotingPower: {s.minProposerVotingPower}")


if __name__ == '__main__':
    if FORK:
        boa.fork(NETWORK, block_identifier="latest")
        boa.env.eoa = USER
    else:
        boa.set_network_env(NETWORK)
        USER = account_load('yb-deployer')
        boa.env.add_account(USER)

    voting = boa.load_abi(os.path.dirname(__file__) + '/TokenVoting.abi.json', name="AragonVoting").at(VOTING_PLUGIN)
    dao = boa.loads_abi(DAO_ABI, name="DAO").at(DAO)

    assert voting.dao() == DAO
    assert dao.hasPermission(VOTING_PLUGIN, DAO, voting.UPDATE_VOTING_SETTINGS_PERMISSION_ID(), b""), \
        "DAO cannot update voting settings"

    current = read_settings(voting)
    print_settings("Current settings", current)
    assert current.votingMode == EARLY_EXECUTION, "Early execution is already off"

    new = current._replace(votingMode=STANDARD)
    print_settings("New settings", new)

    actions = [
        Action(to=VOTING_PLUGIN, value=0, data=voting.updateVotingSettings.prepare_calldata(tuple(new))),
    ]

    title = 'Turn off early execution of DAO votes'
    summary = (
        'Switch the DAO voting plugin from EarlyExecution to Standard voting mode. Currently a proposal whose '
        'outcome is already decided by a supermajority can be executed before its voting period ends. After this change, '
        f'every proposal runs its full voting period ({new.minDuration // 86400} days) before it can be executed. '
        f'Other settings are unchanged: support threshold {new.supportThreshold / 1e4:g}%, '
        f'minimum participation {new.minParticipation / 1e4:g}%, minimum duration {new.minDuration // 86400} days. '
        'Proposals created before this vote is executed, this one included, keep early execution.'
    )
    print(f"\nTitle:   {title}\nSummary: {summary}\n")

    if not FORK:
        proposal_id = voting.createProposal(*Proposal(
            metadata=pin_to_ipfs({
                'title': title,
                'summary': summary,
                'resources': []}).encode(),
            actions=actions,
            allowFailureMap=0,
            startDate=0,
            endDate=0,
            voteOption=0,
            tryEarlyExecution=True
        ))
        print("Proposal ID:", proposal_id)

    else:
        print("Creating this proposal on the fork; whales vote Yes until it can be executed early")
        pid = voting.createProposal(b"fork: " + title.encode(), actions, 0, 0, 0, 0, False)
        assert voting.getProposal(pid)[2].votingMode == EARLY_EXECUTION
        vote_yes_until(voting, pid, lambda: voting.canExecute(pid))
        assert voting.getProposal(pid)[0], "proposal should still be open"
        voting.execute(pid)
        assert voting.getProposal(pid)[1], "proposal not executed"
        print("  executed early, before the voting period ended")

        after = read_settings(voting)
        print_settings("Settings after execution", after)
        assert after == new

        print("Creating a new proposal; whales vote Yes until the early-execution thresholds are met")
        boa.env.time_travel(seconds=86400 + 1)  # proposal creation cooldown
        pid = voting.createProposal(b"fork: test", [], 0, 0, 0, 0, False)
        open_, executed, parameters, *_ = voting.getProposal(pid)
        assert parameters.votingMode == STANDARD
        vote_yes_until(voting, pid, lambda: voting.isSupportThresholdReachedEarly(pid) and voting.isMinParticipationReached(pid))
        assert voting.getProposal(pid)[0], "proposal should still be open"
        assert not voting.canExecute(pid), "Standard mode proposal can be executed early"
        print("  open with early support and participation reached: canExecute is False")
        boa.env.time_travel(seconds=parameters.endDate - boa.env.evm.patch.timestamp + 1)
        assert voting.canExecute(pid)
        print("  after the voting period ended: canExecute is True")
        print("OK")
