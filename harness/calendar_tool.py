"""Natural Plan English calendar adapter. Does not read labels or model configuration."""
from dataclasses import dataclass
import re

DAY=r"Monday|Tuesday|Wednesday|Thursday|Friday"
TIME=r"(?:[01]?\d|2[0-3]):(?:00|30)"
SLOT=re.compile(rf"\b({DAY}), ({TIME}) - ({TIME})\b")


def minutes(value):
    hour,minute=map(int,value.split(":"))
    return hour*60+minute


def stamp(m):
    return f"{m//60:02}:{m%60:02}"


def format_slot(day,t,length):
    return f"{day}, {stamp(t)} - {stamp(t+length)}"


@dataclass(frozen=True)
class Calendar:
    days: tuple
    duration: int
    busy: tuple
    restrictions: tuple
    earliest: bool

    def conflict(self,day,start,end):
        if day not in self.days or start<540 or end>1020 or end-start!=self.duration:
            return "Outside the requested days, working hours or duration."
        for source,windows in (("Existing event",self.busy),("Preference exclusion",self.restrictions)):
            for d,l,r in windows:
                if day==d and l<end and start<r:
                    return f"{source} on {day} from {stamp(l)} to {stamp(r)} conflicts."
        return ""

    def candidates(self):
        for day in self.days:
            for t in range(540,1021-self.duration,30):
                if not self.conflict(day,t,t+self.duration):
                    yield format_slot(day,t,self.duration)

    def issue(self,answer):
        match=SLOT.fullmatch(answer.strip()) if isinstance(answer,str) else None
        if not match:
            return "Use exactly Weekday, HH:MM - HH:MM on a half-hour grid."
        d,s,e=match.groups()
        reason=self.conflict(d,minutes(s),minutes(e))
        if reason:
            return reason
        if self.earliest and next(self.candidates(),None)!=format_slot(d,minutes(s),self.duration):
            return "An earlier valid time exists. The request requires the earliest time."
        return ""

    def repair(self,answer):
        if self.issue(answer):
            return next(self.candidates(),"")
        return answer.strip()


def parse(prompt):
    head,rest=prompt.rsplit("TASK:",1)[1].split("Here are the existing schedules",1)
    days=tuple(re.findall(DAY,head.split("9:00 to 17:00 on ")[1]))
    length={"half an hour":30,"one hour":60}[re.search(r"(half an hour|one hour) between",head)[0].split(" between")[0]]
    body,prefs=rest.split("Find a time",1)[0].split("\n\n",1)
    busy=[]
    for line in body.splitlines():
        day=None
        for m in re.finditer(rf"({DAY}) during|({TIME}) to ({TIME})",line):
            if m[1]:
                day=m[1]
            else:
                if not day:
                    raise ValueError("time without weekday")
                busy.append((day,minutes(m[2]),minutes(m[3])))
    excluded=[]
    for m in re.finditer(rf"({DAY})(?: (before|after) ({TIME}))?",prefs):
        l,r=540,1020
        if m[2]=="before":
            r=minutes(m[3])
        if m[2]=="after":
            l=minutes(m[3])
        excluded.append((m[1],l,r))
    return Calendar(days,length,tuple(busy),tuple(excluded),bool(re.search("earli?est|earlist",prefs)))
