# Setting up FlowCards

## Setup

Clone FlowCards. Then tell your coding agent, such as Opus 5.5: "Set up FlowCards for me and give me a link."

## What you need

In order to work well, you need to have a separate folder for each state your cards can be in. A card changes state when
its file is moved from one folder to another. You also need to have your cards be MD files, and any questions in a card
need to be listed under "Questions:" so FlowCards can give you a box to answer each one.

Your agent connects FlowCards to your project with a JSON settings file, a script that moves cards between states, and a
script that lists the cards in each state.

## Getting started

If you already have lanes and agents and a similar setup, you only need to tell your main agent to set up FlowCards for
you and map it to your existing system.

If your setup does not match, ask a worker to trial a migration to the system for you on a branch so you can try it out.
This needs your project to be in git.

If you do not have lanes or agents, ask your agent to set up FlowCards for you. It will ask which states you want to track
and where to get you going.
