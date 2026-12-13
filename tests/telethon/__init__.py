class TelegramClient:
    def __init__(self,*a,**k): pass
class _EventType:
    class Event: pass
    def __init__(self,*a,**k): pass
class _Events:
    NewMessage=_EventType
    MessageEdited=_EventType
    Album=_EventType
events=_Events()
