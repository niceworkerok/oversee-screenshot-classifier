def callback(message):
    replacements = {
        b"chore(skills): frontend-design": b"feat(skills): frontend-design",
        b"teach(mattpocock/skills) - stateful multi-session teaching": b"teach(mattpocock/skills): stateful multi-session teaching",
    }

    return replacements.get(message.strip(), message)