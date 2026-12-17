def unfenced_lines(lines):
    fenced = False
    for line in lines:
        if line.strip().startswith("```"):
            fenced = not fenced
        elif not fenced:
            yield line
