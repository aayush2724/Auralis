import { motion } from 'framer-motion';
import { useNavigate, useSearchParams } from 'react-router-dom';
import LoginModal from '../components/ui/LoginModal';
import PageNavbar from '../components/layout/PageNavbar';
import HowItWorks from '../components/landing/HowItWorks';
import RobotFeatures from '../components/landing/RobotFeatures';
import Footer from '../components/landing/Footer';
import { FadeUp, Stagger } from '../components/ui/Animations';

const LandingPage = () => {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const showLogin = searchParams.get('login') === 'true';
  
  return (
    <div className="relative bg-white text-neutral-900 font-sans selection:bg-[#f9fafb] selection:text-[#0a0a0a] antialiased flex flex-col">
      {showLogin && <LoginModal />}
      
      <PageNavbar transparent={true} />

      {/* HERO SCROLL WRAPPER */}
  <div className="relative min-h-screen overflow-hidden bg-white">

    {/* Video — right side, same container as before */}
    <div
      className="absolute inset-0 lg:z-0 overflow-hidden pointer-events-none"
      style={{ transform: 'translateZ(0)' }}
    >
      <motion.div
        aria-hidden="true"
        className="h-full w-full bg-gradient-to-br from-[#dce8df] via-[#f4f0e8] to-[#e8d9d4]"
      >
        <div className="absolute right-[12%] top-[18%] h-64 w-64 rounded-full bg-[#8aa98d]/30 blur-3xl" />
        <div className="absolute bottom-[8%] right-[4%] h-80 w-80 rounded-full bg-[#dd6668]/20 blur-3xl" />
      </motion.div>
    </div>

    {/* Static hero text — left side */}
    <div className="relative z-10 h-full min-h-screen flex flex-col
                    justify-center px-8 md:px-12 lg:px-20 max-w-7xl mx-auto">
      <Stagger staggerChildren={0.08} delayChildren={0.12} className="max-w-lg">
        <FadeUp>
        <span className="text-[#dd6668] font-sans tracking-wide uppercase
                         text-sm font-semibold mb-4 block">
          AI SALES INTELLIGENCE
        </span>
        </FadeUp>
        <FadeUp delay={0.04}>
        <h1 className="font-display text-[48px] lg:text-[64px] text-[#0a0a0a]
                       leading-[1.08] mb-6">
          Turn every objection<br />into a closed deal.
        </h1>
        </FadeUp>
        <FadeUp delay={0.08}>
        <p className="font-sans text-xl text-[#6b7280] leading-relaxed mb-10">
          Auralis reads the room in real time — classifying objections,
          adapting to buyer personas, and knowing exactly when to bring
          in a human.
        </p>
        </FadeUp>
        <FadeUp delay={0.12}>
        <div className="flex flex-row items-center gap-4">
          <motion.button
            onClick={() => navigate('/?login=true')}
            whileHover={{ y: -2, scale: 1.01 }}
            whileTap={{ scale: 0.985 }}
            transition={{ type: 'spring', stiffness: 520, damping: 34 }}
            className="bg-[#dd6668] text-white px-7 py-3.5 rounded-full
                       font-sans font-medium text-sm hover:bg-[#c45557]
                       transition-colors shadow-sm"
          >
            Try it now
          </motion.button>
          <motion.button
            onClick={() =>
              document.getElementById('how-it-works')
                ?.scrollIntoView({ behavior: 'smooth' })
            }
            whileHover={{ y: -1 }}
            whileTap={{ scale: 0.985 }}
            transition={{ type: 'spring', stiffness: 520, damping: 34 }}
            className="text-[#dd6668] font-sans font-medium text-sm
                       underline underline-offset-4 hover:opacity-70
                       transition-opacity"
          >
            See how it works
          </motion.button>
        </div>
        </FadeUp>
      </Stagger>
    </div>
  </div>

      <HowItWorks />
      <RobotFeatures />
      <Footer />
    </div>
  );
};

export default LandingPage;
