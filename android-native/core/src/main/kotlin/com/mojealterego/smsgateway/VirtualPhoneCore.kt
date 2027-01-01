package com.mojealterego.smsgateway

/** Platform-neutral native Android domain core. Android Telecom/FCM adapters sit above it. */
enum class NumberTier { PLATINUM, GOLD, SILVER, STANDARD }

data class VirtualNumber(
    val id: String,
    val alias: String,
    val e164: String,
    val tier: NumberTier,
    val score: Int,
    val active: Boolean,
)

sealed interface CallState {
    data object Idle : CallState
    data class Dialing(val target: String, val cli: String) : CallState
    data class Ringing(val caller: String, val target: String) : CallState
    data class Active(val callId: String, val cli: String, val seconds: Int = 0) : CallState
    data class Disconnected(val cause: String) : CallState
}

class VirtualPhoneCore {
    fun generate(prefix: String, tier: NumberTier, count: Int = 8): List<VirtualNumber> {
        require(count in 0..50) { "count must be 0..50" }
        val clean = prefix.filter(Char::isDigit).padStart(5, '0').take(5)
        val sequences = listOf("123456", "234567", "345678", "456789", "987654", "876543")
        val output = mutableListOf<VirtualNumber>()
        var index = 0
        while (output.size < count && index < 15_000) {
            val suffix = when (tier) {
                NumberTier.PLATINUM -> if (index % 2 == 0) (index % 10).toString().repeat(6) else sequences[index % sequences.size]
                NumberTier.GOLD -> (100 + index % 900).toString().padStart(3, '0').repeat(2)
                else -> ((index * 7919 + 104729) % 1_000_000).toString().padStart(6, '0')
            }
            val number = "+$clean$suffix"
            if (output.none { it.e164 == number }) {
                output += VirtualNumber("num_$clean$suffix", "VIP-${number.takeLast(4)}", number, tier, if (tier == NumberTier.PLATINUM) 100 else if (tier == NumberTier.GOLD) 80 else 10, output.isEmpty())
            }
            index++
        }
        return output
    }

    fun transition(state: CallState, event: String): CallState = when {
        event == "disconnect" -> CallState.Disconnected("local_or_remote")
        event == "answer" && state is CallState.Ringing -> CallState.Active("local-call", state.target)
        event == "ring" && state is CallState.Dialing -> CallState.Ringing(state.target, state.cli)
        else -> state
    }
}
