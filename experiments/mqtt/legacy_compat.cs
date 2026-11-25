// Compatibility shim for the archived MQTT sources; the originals are unchanged.
using System;
using System.Linq;
using Peach.Core;
using Peach.Core.Dom;
using Peach.LLM.Generated.Dom.MQTT;

namespace Peach.LLM.Core
{
    public static class LegacyMqttExtensions
    {
        public static bool IsIn(this DataElement obj, string name)
        {
            for (var current = obj; current != null; current = current.parent)
                if (current.Name == name || current.referenceName == name ||
                    current.Name.Contains("_" + name) ||
                    (current.referenceName != null && current.referenceName.Contains("_" + name)))
                    return true;
            return false;
        }
        private static bool IsNumeric(Variant value)
        {
            var type = value.GetVariantType();
            return type == Variant.VariantType.Int || type == Variant.VariantType.Long ||
                   type == Variant.VariantType.ULong;
        }
        public static byte GetUint8(this Number number)
        {
            var value = number.InternalValue;
            if (!IsNumeric(value)) { var bytes = number.Bytes(); return bytes.Length > 0 ? bytes[0] : (byte)0; }
            return (byte)(ulong)value;
        }
        public static ushort GetUint16(this Number number)
        {
            var value = number.InternalValue;
            if (!IsNumeric(value)) { var bytes = number.Bytes(); return BitConverter.ToUInt16(bytes, bytes.Length - Math.Min(2, bytes.Length)); }
            return (ushort)(ulong)value;
        }
        public static uint GetVarInt(this MqttVarInt number)
        {
            var value = number.InternalValue;
            if (!IsNumeric(value))
            {
                var bytes = number.Bytes(); uint result = 0; int multiplier = 1;
                foreach (var encoded in bytes) { result += (uint)(encoded & 127) * (uint)multiplier; if ((encoded & 128) == 0) break; multiplier *= 128; }
                return result;
            }
            return (uint)(ulong)value;
        }
        public static byte[] ToMqttString(this string value)
        {
            var bytes = System.Text.Encoding.UTF8.GetBytes(value);
            var length = (ushort)bytes.Length;
            return new[] { (byte)(length >> 8), (byte)(length & 0xff) }.Concat(bytes).ToArray();
        }
    }
}
