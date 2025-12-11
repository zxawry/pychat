#!/usr/bin/env python

import asyncio
import uuid
import json
import hashlib
import base64
import secrets

from websockets.asyncio.server import serve
from websockets.exceptions import *

USERS = {}

TEXTS = {
	"REPLY_NOT_FOUND": "Cannot reply to nobody",
	"WHISPER_NOT_FOUND": "Could not find user in channel",
	"UNKNOWN_COMMAND": "Unknown command",
	"INVITE_SELF": "Why would you want to invite yourself?",
	"INVITE_NOT_FOUND": "Could not find user in channel",
	"JOIN_TAKEN_NICK": "Nickname taken",
	"JOIN_INVALID_NICK": "Nickname must consist of up to 24 letters, numbers, and underscores"
}

SALT = "wot?"

def is_name_valid(text):
	# no more than 24 characters
	if len(text) > 24:
		return False

	# ignore underscores because valid
	text = text.replace("_", "")

	# what remains must be alpha-numeric
	return text.isalnum()
	
def get_hash(text):
	sha = hashlib.sha256()
	sha.update(text.encode() + SALT.encode())
	return base64.urlsafe_b64encode(sha.digest()).decode()[:6]

def get_address(websocket):
	proxied_address = (websocket.request and websocket.request.headers.get("X-Forwarded-For"))
	logical_address = (websocket.remote_address and websocket.remote_address[0])
	return (proxied_address or logical_address)

def is_nick_taken(nick, channel):
	for user in USERS.values():
		if user['channel'] == channel:
			if user['nick'].lower() == nick.lower():
				return True
	return false

async def _send(data, user):
	websocket = user['socket']
	await websocket.send(json.dumps(data))

async def _broadcast(data, channel):
	for user in USERS.values():
		if channel == user.get('channel'):
			await _send(data, user)

async def ping(user, args):
	# do nothing here for now
	return

async def _unknown(user, args):
	await _send({'cmd': 'warn', 'text': TEXTS['UNKNOWN_COMMAND'] }, user)

async def join(user, args):
	channel = args['channel']
	nick = args['nick']

	if user['nick']:
		# already joined
		return

	channel = channel.strip()
	if not channel:
		# must join a non-blank channel
		return

	# process nick and password
	nick, _, password = nick.partition("#")

	nick = nick.strip()
	if not is_name_valid(nick):
		await _send({'cmd': 'warn', 'text': TEXTS['JOIN_INVALID_NICK'] }, user)
		return

	if password:
		user['trip'] = get_hash(password)

	# check if nickname is taken
	for _user in USERS.values():
		if _user['channel'] == channel:
			if _user['nick'].lower() == nick.lower():
				await _send({'cmd': 'warn', 'text': TEXTS['JOIN_TAKEN_NICK'] }, user)
				return

	# announce the new user
	await _broadcast({'cmd': 'onlineAdd', 'nick': nick }, channel)

	# finally you can join the channel
	user['channel'] = channel
	user['nick'] = nick

	# inform the new user about online users
	nicks = []
	for _user in USERS.values():
		if _user['channel'] == channel:
			nicks.append(_user['nick'])
	await _send({'cmd': 'onlineSet', 'nicks': nicks }, user)

async def chat(user, args):
	text = args['text']

	# no point in chatting if not in a channel
	if not user['channel']:
		return

	# TODO: Add a method to parse user-input texts
	# strip leading and trailing whitespaces for now
	text = text.strip()
	
	data = { 'cmd': 'chat', 'nick': user['nick'], 'text': text }
	if user['trip']:
		data['trip'] = user['trip']

	await _broadcast(data, user['channel'])

async def emote(user, args):
	# TODO:
	print(f"[debug] emote request received from {user['nick']}: {args}")
	return

async def invite(user, args):
	nick = args['nick']

	# no invites before joining
	if not user['channel']:
		return

	friend = None
	for _user in USERS.values():
		if _user['channel'] == user['channel'] and _user['nick'] == nick:
			friend = _user
			break

	if not friend:
		await _send({'cmd': 'warn', 'text': TEXTS['INVITE_NOT_FOUND'] }, user)
		return
	
	if friend == user:
		await _send({'cmd': 'warn', 'text': TEXTS['INVITE_SELF'] }, user)
		return

	channel = secrets.token_urlsafe(6)
	await _send({'cmd': 'info', 'text': f"You invited {friend['nick']} to ?{channel}"}, user)
	await _send({'cmd': 'info', 'text': f"{user['nick']} invited you to ?{channel}"}, friend)

async def _reply(user, args):
	payload = args['text']

	# extract command and text from payload
	cmd, _, text = payload.partition(" ")
	# double-check if the command is valid
	if cmd != "/reply" and cmd != "/r":
		await _send({'cmd': 'warn', 'text': f"It ended up somewhere, it shouldn't have!"}, user )
		return

	# text is required
	if not text:
		await _send({'cmd': 'warn', 'text': f"usage: {cmd} <text>"}, user )
		return

	# TODO: Add a method to parse user-input texts
	# strip leading and trailing whitespaces for now
	text = text.strip()

	# TODO: Make this a little more clean
	# a target nick for replying to is required
	nick = user.get('reply')
	if not nick:
		await _send({'cmd': 'warn', 'text': TEXTS['REPLY_NOT_FOUND'] }, user)
		return

	await whisper(user, {'cmd': 'whisper', 'channel': user['channel'], 'nick': nick, 'text': text})

async def _whisper(user, args):
	payload = args['text']

	# extract command from payload
	cmd, _, payload = payload.partition(" ")
	# double-check if the command is valid
	if cmd != "/whisper" and cmd != "/w":
		await _send({'cmd': 'warn', 'text': f"It ended up somewhere, it shouldn't have!"}, user )
		return

	# extract nick and text from payload
	nick, _, text = payload.partition(" ")

	# remove "@" from the nick just in case
	if nick.startswith("@"):
		nick = nick.replace("@", "")

	# both nick and text are required
	if not nick or not text:
		await _send({'cmd': 'warn', 'text': f"usage: {cmd} <nick> <text>"}, user )
		return

	# TODO: Add a method to parse user-input texts
	# strip leading and trailing whitespaces for now
	text = text.strip()

	await whisper(user, {'cmd': 'whisper', 'channel': user['channel'], 'nick': nick, 'text': text})

async def whisper(user, args):
	nick = args['nick']
	text = args['text']

	# no point in whispering if not in a channel
	if not user['channel']:
		return

	# TODO: Add a method to parse user-input texts
	# strip leading and trailing whitespaces for now
	text = text.strip()

	# TODO: may use 'isempty' here
	# NOTE: this pattern is also needed somewhere else
	# no need to send empty text
	if not text:
		return

	# TODO: need to find user here, perhaps we need a method for this
	# NOTE: this pattern is also needed in 'invite' routine
	target = None
	for _user in USERS.values():
		if _user['channel'] == user['channel'] and _user['nick'] == nick:
			target = _user
			break

	if not target:
		await _send({'cmd': 'warn', 'text': TEXTS['WHISPER_NOT_FOUND'] }, user)
		return

	# NOTE: using the legacy form of 'whisper' response
	args.clear()
	args['cmd'] = 'info'
	args['type'] = 'whisper'
	args['text'] = f"You whispered to {target['nick']}: {text}"
	await _send(args, user)

	# NOTE: using the legacy form of 'whisper' response
	args.clear()
	args['cmd'] = 'info'
	args['type'] = 'whisper'
	args['from'] = user['nick']
	args['trip'] = user['trip']
	args['text'] = f"{user['nick']} whispered: {text}"
	await _send(args, target)

	# store nick for target user so they know who to reply to
	target['reply'] = user['nick']

async def disconnect(user):
	if user['channel']:
		await _broadcast({'cmd': 'onlineRemove', 'nick': user['nick'] }, user['channel'])

	user['channel'] = None
	user['nick'] = None
	user['trip'] = None

async def handler(websocket):
	global USERS

	try:
		auth = uuid.uuid4()
		user = { 'socket': websocket, 'nick': None, 'channel': None, 'trip': None }
		USERS[auth] = user

		print(f"[debug] connection received: {auth} -> {get_address(websocket)}")

		async for message in websocket:
			args = json.loads(message)

			# check for inline commands within texts
			if args['cmd'] == "chat" and args['text'].startswith("/"):
				cmd = args['text'].partition(" ")[0]
			else:
				cmd = args['cmd']

			# dispacth regularly according to 'cmd'
			match cmd:
				case "join":
					await join(user, args)
				case "chat":
					await chat(user, args)
				case "emote":
					await emote(user, args)
				case "invite":
					await invite(user, args)
				case "whisper":
					await whisper(user, args)
				case "ping":
					await ping(user, args)
				case "/whisper" | "/w":
					await _whisper(user, args)
				case "/reply" | "/r":
					await _reply(user, args)
				case _:
					print(f"[debug] invalid command: {args}")
					# also warn user for inline commands
					if args['cmd'] == "chat":
						await _unknown(user, args)

	except ConnectionClosed as e:
		print(f"[debug] connection closed: {auth} -> {get_address(websocket)}")

	except Exception as e:
		print(f"[error] an unknown error occured: {auth} -> {get_address(websocket)}")
		raise e

	finally:
		del USERS[auth]
		await disconnect(user)
		print(f"[debug] connection closed: {auth} -> {get_address(websocket)}")

async def main():

	try:
		async with serve(handler, "127.0.0.1", 6060):
			await asyncio.get_running_loop().create_future() # run forever

	except InvalidHandshake as e:
		print(f"[error] handshake protocol error: {e}")

	except SecurityError as e:
		print(f"[error] handshake security error: {e}")

	except NegotiationError as e:
		print(f"[error] handshake negotiation error: {e}")

	except OSError as e:
		print(f"[error] server startup/runtime error: {e}")

	except Exception as e:
		print(f"[error] an unknown error occurred: {e}")

if __name__ == "__main__":
	asyncio.run(main())
