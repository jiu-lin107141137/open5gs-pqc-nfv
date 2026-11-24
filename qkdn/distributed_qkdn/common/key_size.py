"""Application sizing and legacy whole-block plan compatibility."""
def blocks(size=256):
    if type(size) is not int or not 128 <= size <= 4096 or size % 8:
        raise ValueError('size must be a multiple of 8 between 128 and 4096 bits')
    return (size+255)//256


def split(material, number, size=256):
    stride=blocks(size)*32
    if len(material)!=number*stride:
        raise ValueError('application material length mismatch')
    return [material[i*stride:i*stride+size//8] for i in range(number)]


def validate_inputs(bits, count, needed):
    if (not isinstance(bits,list) or len(bits)!=count or not 1<=len(bits)<=512
        # A single BB84 round may yield a larger raw pool row than the
        # 256-bit TLS key. Delivery consumes only the requested prefix and
        # preserves the tail for later requests.
        or any(type(b) is not int or not 8<=b<=4096 or b%8 for b in bits)
        or sum(bits)<needed or sum(bits[:-1])>=needed):
        raise ValueError('invalid material allocation')
