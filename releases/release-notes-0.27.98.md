## Frontier 0.27.98

- Messages you send while a Claude turn is working now reach it mid-turn (it reads them at its next step) instead of waiting for the turn to end. Other agents still queue them. Ctrl Enter still stops a turn that cannot take the message and sends it now.
- Messages from another session (message_session) reach a busy Claude turn the same way.
